"""ORM entity for prompt templates (``Prompt`` table)."""
from ..config.connection_engine import declarativeBase
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy import TEXT, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from uuid import uuid4, UUID
from datetime import datetime, timezone
from sqlalchemy import DateTime

class Prompt(declarativeBase):
    """
    A prompt template, one row per ``type`` (unique).

    Columns:
        type:       Which prompt this is (e.g. the answering system prompt).
        context:    The template text, with its placeholders.
        created_on / updated_on: Timestamps; ``updated_on`` moves on every update.
    """
    __tablename__ = 'Prompt'
    # FIX: fetchPrompt() uses one_or_none(), which raises if two rows share a
    # type -- and upsert() has no protection against creating a second one.
    __table_args__ = (UniqueConstraint('type', name='uq_prompt_type'),)
    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    type: Mapped[str] = mapped_column(TEXT, nullable=False)
    context: Mapped[str] = mapped_column(TEXT, nullable=False)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default = lambda: datetime.now(timezone.utc))
    # FIX: no onupdate, so updated_on never moved on its own. PromptDao now
    # sets it explicitly too, but the column should carry the behaviour.
    updated_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default = lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
        
    
    def __init__(
        self, 
        type:str, 
        context: str, 
        # FIX: was a required positional. PromptDao.upsert constructs
        # Prompt(type=..., context=...) with no created_on, so creating a
        # prompt for the first time raised TypeError -- the column already had
        # a default; the constructor was the only thing preventing it applying.
        created_on:datetime | str | None = None
    ):
        """Create a prompt row; ``updated_on`` starts equal to ``created_on``."""
        self.id = uuid4()
        self.type = type
        self.context = context
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on,str) else created_on
        self.updated_on = self.created_on
        
    def __str__(self):
        """Short readable description, for logs and debugging."""
        return (f" Prompt -> id:{self.id}, Type: {self.type} Context: {self.context}")