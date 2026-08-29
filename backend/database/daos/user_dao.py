from sqlalchemy.orm import Session
from ..entities.user import User
from database.crypt.encrypt_decrypt import hash_password
import logging

log = logging.getLogger(__name__)


class UserDao:
    def create(self, session: Session, user_data: User) -> bool:
        try:
            user_data.password = hash_password(user_data.password)
            session.add(user_data)
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in UserDao.create: %s", e)
            raise

    def fetchUser(self, session: Session, username: str) -> User | None:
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