"""
Data access for login sessions.

A row is written at every successful login and holds the issued JWT in
``session_token`` together with ``expires_at`` and a ``revoked`` flag. The
auth layer checks this row on each request, which is what makes logout
effective server-side: a revoked token is refused even if its signature and
expiry are still valid.

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy.orm import Session
from sqlalchemy import desc
from database.entities.session import Session as SessionModel
from uuid import UUID
import logging

log = logging.getLogger(__name__)


class SessionDao:
    """Reads and writes ``Session`` (login session) rows."""
    def create(self, session: Session, ses: SessionModel) -> bool:
        """
        Insert a new login session row.

        Returns:
            True once the row is flushed.
        """
        try:
            session.add(ses)
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in SessionDao.create: %s", e)
            raise

    # FIX (critical), three bugs in four lines:
    #
    # 1. It filtered `SessionModel.id == token_id`, but what the auth layer
    #    holds is the JWT *string* stored in session_token -- never the row id.
    #    So it always matched nothing.
    # 2. `session_token.revoked = False` sets revoked to FALSE. That is the
    #    opposite of revoking; logout would have un-revoked the session had the
    #    lookup ever worked.
    # 3. `session.commit()` inside a DAO, while @transactional owns the
    #    transaction -- committing mid-unit-of-work breaks the caller's
    #    rollback guarantee.
    #
    # Also: it did not handle a missing row, so `session_token.revoked` was an
    # AttributeError on None.
    def revokeToken(self, session: Session, token: str) -> bool:
        """
        Mark the session holding ``token`` as revoked (used by logout).

        Args:
            token: The JWT string, as stored in ``session_token``.

        Returns:
            True if a session was found and revoked, False if none matched.
        """
        try:
            row = (
                session.query(SessionModel)
                .filter(SessionModel.session_token == token)
                .one_or_none()
            )
            if row is None:
                return False
            row.revoked = True
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in SessionDao.revokeToken: %s", e)
            raise

    def fetchByToken(self, session: Session, token: str) -> SessionModel | None:
        """
        Find the session row for a JWT string.

        Returns:
            The matching row, or None.
        """
        # FIX: same id-vs-token confusion as revokeToken. current_user() calls
        # session_is_active(token=<jwt string>) on every authenticated request,
        # so this returned None every time and every request was rejected with
        # "Session is no longer active".
        try:
            return (
                session.query(SessionModel)
                .filter(SessionModel.session_token == token)
                .one_or_none()
            )
        except Exception as e:
            log.exception("Error in SessionDao.fetchByToken: %s", e)
            raise

    def fetchSessionsByUserId(self, session: Session, user_id: UUID) -> list[SessionModel]:
        """Every session row (active, expired or revoked) of one user."""
        # FIX: was named fetchSessionByUsedId ("Used" for "User").
        try:
            return session.query(SessionModel).filter(SessionModel.user_id == user_id).all()
        except Exception as e:
            log.exception("Error in SessionDao.fetchSessionsByUserId: %s", e)
            raise

    def fetchAll(self, session: Session) -> list[SessionModel]:
        """Every session row in the table."""
        try:
            return session.query(SessionModel).all()
        except Exception as e:
            log.exception("Error in SessionDao.fetchAll: %s", e)
            raise

    def fetchByUserIdLastOne(self, session: Session, user_id: UUID) -> SessionModel | None:
        """
        The most recently created session of a user.

        Returns:
            The newest row by ``created_on``, or None if the user has none.
        """
        try:
            # FIX: the method promises the *last* session but ordered ascending,
            # so it returned the oldest. And `.one()` raises when a user has
            # more than one session, which is the normal case.
            return (
                session.query(SessionModel)
                .filter(SessionModel.user_id == user_id)
                .order_by(desc(SessionModel.created_on))
                .first()
            )
        except Exception as e:
            log.exception("Error in SessionDao.fetchByUserIdLastOne: %s", e)
            raise

    def deleteExpired(self, session: Session) -> int:
        """Housekeeping: nothing prunes this table, so it grows forever."""
        from datetime import datetime, timezone
        rows = (
            session.query(SessionModel)
            .filter(SessionModel.expires_at < datetime.now(timezone.utc))
            .delete(synchronize_session=False)
        )
        session.flush()
        return rows