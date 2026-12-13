"""
Data access for user accounts (admins and editors).

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy.orm import Session
from ..entities.user import User
from database.crypt.encrypt_decrypt import hash_password
import logging

log = logging.getLogger(__name__)


class UserDao:
    """Reads and writes ``User`` rows."""
    def create(self, session: Session, user_data: User) -> bool:
        """
        Insert a new user, hashing its password first.

        Args:
            session:   Active session.
            user_data: A ``User`` whose ``password`` holds the PLAIN-TEXT password.
                       It is replaced in place with its bcrypt hash before insert.

        Returns:
            True once the row is flushed.
        """
        try:
            user_data.password = hash_password(user_data.password)
            session.add(user_data)
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in UserDao.create: %s", e)
            raise

    def fetchUser(self, session: Session, username: str) -> User | None:
        """
        Look up a user by username.

        Returns:
            The ``User``, or None if no such username exists.
        """
        # FIX (critical): this ended in `.all()`, so it returned a LIST.
        #
        # funcs.login_user then does:
        #     if user is None: ...            # a list is never None
        #     check_passwords(password, user.password)   # AttributeError
        #
        # An empty result came back as [] rather than None, so the "no such
        # user" branch never fired either. Login could not succeed or fail
        # cleanly -- it raised.
        try:
            return session.query(User).filter(User.user_name == username).one_or_none()
        except Exception as e:
            log.exception("Error in UserDao.fetchUser: %s", e)
            raise