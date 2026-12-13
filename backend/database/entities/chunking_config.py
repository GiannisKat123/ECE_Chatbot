"""ORM entity for the single-row chunking configuration (``Chunking_Config`` table)."""
from ..config.connection_engine import declarativeBase
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy import TEXT, ForeignKey, DateTime, Integer, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from uuid import uuid4, UUID
from datetime import datetime, timezone
from sqlalchemy import DateTime
from enum import Enum

class ChunkStrategy(str, Enum):
    """Unit chunk sizes are measured in: characters or tokens."""
    CHAR = 'char'
    TOKEN = 'token'

class ChunkingConfig(declarativeBase):
    """
    How documents are split into chunks.

    Columns:
        max_num / min_num: Upper and lower bound of a chunk's size.
        overlap:           Size shared between neighbouring chunks.
        strategy:          Unit of the three numbers: 'char' or 'token'.

    Database CHECK constraints enforce ``max_num > min_num``,
    ``0 <= overlap < max_num`` and a valid strategy.
    """
    __tablename__ = 'Chunking_Config'
    __table_args__ = (
        CheckConstraint("max_num > min_num", name="ck_config_max_gt_min"),
        CheckConstraint("overlap >= 0 AND overlap < max_num", name="ck_config_overlap"),
        CheckConstraint("strategy IN ('char','token')", name="ck_config_strategy"),
    )
    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    max_num: Mapped[int] = mapped_column(Integer, nullable=False)
    min_num: Mapped[int] = mapped_column(Integer, nullable=False)
    overlap: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # FIX: annotated Mapped[int] on a TEXT column holding 'char'/'token'.
    strategy: Mapped[str] = mapped_column(TEXT, nullable=False)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default = lambda: datetime.now(timezone.utc))
    updated_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default = lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
        
    
    def __init__(
        self, 
        max_num:int, 
        min_num: int, 
        # FIX: overlap and strategy had no defaults and created_on was a
        # required positional, so the DAO could not seed a default row.
        overlap: int = 0,
        strategy: str = 'token',
        created_on:datetime | str | None = None
    ):
        """Create a config row; ``updated_on`` starts equal to ``created_on``."""
        self.id = uuid4()
        self.max_num = max_num
        self.min_num = min_num
        self.overlap = overlap
        self.strategy = strategy
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on,str) else created_on
        self.updated_on = self.created_on
        
    def __str__(self):
        """Short readable description, for logs and debugging."""
        return (f" ChunkingConfig -> id:{self.id}, Max_Num: {self.max_num} Min_Num:{self.min_num} Strategy: {self.strategy} Overlap: {self.overlap} ")