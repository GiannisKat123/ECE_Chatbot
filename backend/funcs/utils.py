"""
Authentication helpers: JWT creation and checking, and the FastAPI
dependencies that guard routes.

* ``create_access_token`` -- sign a JWT and return it with its expiry.
* ``current_user``        -- dependency: user from the auth cookie, or 401.
* ``require_staff``       -- dependency: admin or editor, else 403.
* ``require_admin``       -- dependency: admin only, else 403.

The token travels in an HttpOnly cookie named ``COOKIE_NAME``. A token is
accepted only if its signature and expiry are valid AND its session row is
still active, so logout takes effect immediately.
"""
# FIX: was `from jose import jwt, JWTError, ExpiredSignatureError`.
# python-jose has had no release since 2021 and carries CVE-2024-33663
# (algorithm confusion) and CVE-2024-33664 (JWT bomb). PyJWT (`pyjwt[crypto]`)
# is maintained and produces identical HS256 tokens, so existing sessions
# stay valid across the switch.
import jwt
from jwt import ExpiredSignatureError, PyJWTError as JWTError
from database.config.config import settings
from datetime import datetime, timedelta, timezone
from api.models import UserDetails
from fastapi import Cookie, Depends, HTTPException, status
from funcs.funcs import session_is_active

COOKIE_NAME = 'token'


def create_access_token(data: dict, option: str = 'cookie'):
    """Return (encoded_jwt, expires_at)."""
    # FIX: the original assigned `expiration_time` in two if-branches, never
    # used it, and then always computed the expiry from
    # ACCESS_TOKEN_EXPIRE_MINUTES anyway -- so the 'verification' option was a
    # no-op. It also left `expiration_time` unbound for any other value of
    # `option`. Now the option actually selects the lifetime, and an unknown
    # option fails loudly instead of silently issuing a session-length token.
    if option == 'cookie':
        minutes = settings.ACCESS_TOKEN_EXPIRE_MINUTES
    elif option == 'verification':
        minutes = settings.VERIFICATION_TOKEN_EXPIRE_MINUTES
    else:
        raise ValueError(f"Unknown token option: {option!r}")

    encoding = data.copy()
    expires = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    encoding.update({'exp': expires})
    # NOTE: settings.SECRET_KEY did not exist before -- see config.py.
    return jwt.encode(encoding, settings.SECRET_KEY, algorithm=settings.ALGORITHM), expires


def verify_token(token: str):
    """Decode and verify a JWT; return its claims, or None if it is invalid or expired."""
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except ExpiredSignatureError:
        return None
    except JWTError:
        return None


# Roles, in one place so a typo cannot silently grant or deny access. `role` is
# carried in the JWT claims, so a change here takes effect for a user only after
# they sign in again -- which is the correct behaviour for a demotion that must
# not be bypassable by keeping a tab open, but means a promotion needs a new
# login to take effect.
ROLE_ADMIN = 'admin'
ROLE_EDITOR = 'editor'
STAFF_ROLES = frozenset({ROLE_ADMIN, ROLE_EDITOR})


def current_user(token: str | None = Cookie(default=None, alias=COOKIE_NAME)) -> UserDetails:
    """
    FastAPI dependency: the signed-in user, read from the auth cookie.

    Raises 401 when the cookie is missing, the token is invalid or expired, or
    its session was revoked.
    """
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing authentication token")
    claims = verify_token(token)
    if not claims:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token")
    # NOTE: `token` here is the raw JWT string, not a UUID. funcs.session_is_active
    # is annotated to match (it was `token_id: UUID`, which was never true).
    if not session_is_active(token=token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session is no longer active")
    # FIX: this said `usename=` -- a typo. UserDetails.username is required, so
    # this raised ValidationError on EVERY authenticated request, including the
    # /auth/me call the frontend makes on boot. That single character logged
    # every user out permanently.
    return UserDetails(
        username=claims.get('sub', ''),
        role=claims.get('role', ''),
        email=claims.get('email', ''),
    )


# FIX: the parameter was annotated `UserCredentials` while current_user returns
# a UserDetails. Depends() ignores the annotation for validation, so it never
# broke -- but it made the type checker useless exactly where the role check
# lives.
def require_admin(user: UserDetails = Depends(current_user)) -> UserDetails:
    """
    Full administrator. Guards account management and nothing else.

    Kept strict on purpose: this is the dependency that decides who may create
    and delete accounts, so widening it to include editors would let an editor
    promote themselves.
    """
    if user.role != ROLE_ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator role required")
    return user


def require_staff(user: UserDetails = Depends(current_user)) -> UserDetails:
    """
    Anyone who may operate the dashboard: an administrator or an editor.

    Everything except account management uses this. Before roles existed there
    was only `require_admin`, and every router used it -- so introducing an
    editor without this would have created accounts that can log in and then
    get 403 from every screen, which looks like a broken login rather than a
    permission boundary.
    """
    if user.role not in STAFF_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Dashboard access required")
    return user