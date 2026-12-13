"""
ORM entity for the single-row retrieval rules configuration (``Retrieval_Config`` table).
"""
from datetime import datetime, timezone
from uuid import UUID, uuid4
from sqlalchemy import TEXT, DateTime
from sqlalchemy.dialects.postgresql import JSONB, UUID as pgUUID
from sqlalchemy.orm import Mapped, mapped_column
from ..config.connection_engine import declarativeBase

class RetrievalConfig(declarativeBase):
    """
    Single-row table holding what the corpus *is*, as opposed to how the
    machine runs.
 
    Operational knobs (pool size, which stages are on, model names) stay in
    the environment because they are a deployment concern. Domain knowledge --
    what an identifier looks like, which chunks belong together, how a source
    cites itself -- lives here because it changes when the documents change,
    and an admin should be able to change it without a redeploy.
    """
    
    __tablename__ = "Retrieval_Config"
    id:Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    preset: Mapped[str] = mapped_column(TEXT, nullable=False, default='generic')
    rules: Mapped[dict] = mapped_column(JSONB, nullable=False, default = dict)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda:datetime.now(timezone.utc))
    
    def __init__(self, rules: dict | None = None, preset: str = 'generic', created_on: datetime | str | None = None):
        """Create the config row; empty ``rules`` become ``{"language": "auto"}``."""
        self.id = uuid4()
        self.rules = rules or {"language" : "auto"}
        self.preset = preset
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on,str) else created_on
        self.updated_on = self.created_on
        # NOTE: leaving created_on/updated_on as None is safe -- the column
        # defaults still fire at flush even when the attribute is explicitly
        # set to None. (checked against sqlalchemy 2.0.) indexing.get_retriever
        # reads stored.updated_on.isoformat(), which is why this matters.
        
    def __str__(self):
        """Short readable description, for logs and debugging."""
        return (f"Retrieval Configuration: {self.id} Rules: {self.rules}, Preset: {self.preset}")