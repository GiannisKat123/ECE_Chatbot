"""ORM entity for admin/editor accounts (``User`` table)."""
from ..config.connection_engine import declarativeBase
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy import TEXT, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from uuid import uuid4, UUID
from datetime import datetime, timezone
from sqlalchemy import DateTime


class User(declarativeBase):
    """
    An account that can sign in to the admin dashboard.

    Columns:
        user_name: Unique login name.
        password:  bcrypt hash (hashed by UserDao.create, never plain text once stored).
        role:      'admin' or 'editor'.
        email:     Contact address.
        sessions:  Related Session rows.
    """
    __tablename__ = 'User'
    # FIX: fetchUser looks users up by user_name and login must not depend on
    # which duplicate it happens to find.
    __table_args__ = (UniqueConstraint('user_name', name='uq_user_user_name'),)

    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    user_name: Mapped[str] = mapped_column(TEXT, nullable=False, index=True)
    password: Mapped[str] = mapped_column(TEXT, nullable=False)
    role: Mapped[str] = mapped_column(TEXT, nullable=False)
    email: Mapped[str] = mapped_column(TEXT, nullable=False)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    # FIX (critical): this was
    #     relationship("Session", back_populates="User", ...)
    # back_populates must name the *attribute on the other class*, not the
    # class name. Session had no relationship back to User at all, so this
    # raised at mapper-configuration time on the first query anywhere:
    #     InvalidRequestError: Mapper[Session(Session)] has no property 'User'
    # Session.user is now declared to match. (checked.)
    sessions = relationship("Session", back_populates="user", cascade='all, delete-orphan')

    def __init__(
        self,
        user_name: str,
        password: str,
        role: str,
        email: str,
        # FIX: was a required positional, so User(...) could not be constructed
        # without inventing a timestamp the column already defaults.
        created_on: datetime | str | None = None
    ):
        """
        Create a user; ``password`` is the plain text here and is hashed by UserDao.create.
        """
        self.id = uuid4()
        self.user_name = user_name
        self.password = password
        self.role = role
        self.email = email
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on, str) else created_on

    def __str__(self):
        """Short readable description, for logs and debugging."""
        return f"Admin -> id:{self.id}, Username: {self.user_name} Email: {self.email}"