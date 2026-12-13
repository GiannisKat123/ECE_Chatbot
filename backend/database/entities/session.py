"""ORM entity for login sessions (``Session`` table)."""
from ..config.connection_engine import declarativeBase
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy import TEXT, ForeignKey, DateTime, Boolean
from sqlalchemy.orm import Mapped, mapped_column, relationship
from uuid import uuid4, UUID
from datetime import datetime, timezone, timedelta


class Session(declarativeBase):
    """
    One login session: the JWT issued at login and whether it is still valid.

    Columns:
        user_id:       Owning User (rows are deleted with the user).
        session_token: The JWT string; indexed because every authenticated request
                       looks it up.
        revoked:       Set to True by logout.
        expires_at:    When the token stops being accepted.
    """
    __tablename__ = 'Session'
    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), ForeignKey('User.id', ondelete='CASCADE'), nullable=False)
    # FIX: every lookup goes through this column (fetchByToken / revokeToken),
    # and it was unindexed -- a full table scan on every authenticated request.
    session_token: Mapped[str] = mapped_column(TEXT, nullable=False, index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    # FIX: the counterpart to User.sessions -- see the note in user.py. Without
    # it, mapper configuration failed for the whole registry.
    user = relationship("User", back_populates="sessions")

    def __init__(
        self,
        user_id: UUID,
        session_token: str,
        expires_at: datetime | None = None,
        revoked: bool = False,
        created_on: datetime | str | None = None
    ):
        """Create a session; ``expires_at`` defaults to 8 hours from now."""
        # FIX (critical): the signature was
        #     (user_id, session_token, revoked, expires_at, created_on)
        # with everything required, but funcs.create_token constructs it as
        #     SessionModel(user.id, token, expires_at)
        # -- so `expires_at` bound to `revoked`, `expires_at` went missing, and
        # every login raised TypeError. Reordered to match the only caller, and
        # given defaults for the two the caller does not pass.
        self.id = uuid4()
        self.user_id = user_id
        self.session_token = session_token
        self.revoked = revoked
        self.expires_at = expires_at or (datetime.now(timezone.utc) + timedelta(hours=8))
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on, str) else created_on

    def __str__(self):
        """
        Short readable description, for logs and debugging.

        Leaves out ``session_token`` on purpose: it is a valid bearer credential
        until it expires, so printing it would let anyone who can read the logs
        sign in as this user.
        """
        return (f"Session -> id:{self.id}, user_id:{self.user_id}, "
                f"revoked:{self.revoked}, expires_at:{self.expires_at}")

    @property
    def is_active(self) -> bool:
        """
        True when the session is not revoked and not yet expired (naive times are treated as UTC).
        """
        expires = self.expires_at
        # FIX: a naive datetime here raises "can't compare offset-naive and
        # offset-aware datetimes". The column is timezone-aware, but a row
        # written by an older code path (or by SQLite in a test) can come back
        # naive, and this property runs on every authenticated request.
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return not self.revoked and expires is not None and expires > datetime.now(timezone.utc)