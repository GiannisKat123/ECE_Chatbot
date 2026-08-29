from ..config.connection_engine import declarativeBase
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy import TEXT, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from uuid import uuid4, UUID
from datetime import datetime, timezone
from sqlalchemy import DateTime


class DocumentChunk(declarativeBase):
    __tablename__ = 'DocumentChunk'
    __table_args__ = (UniqueConstraint('document_id', 'chunk_id', name='uq_chunk_per_document'),)
    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), ForeignKey('Document.id', ondelete='CASCADE'), nullable=False)
    chunk_id: Mapped[int] = mapped_column(Integer, nullable=False)
    node_id: Mapped[str] = mapped_column(TEXT, nullable=False)
    text: Mapped[str] = mapped_column(TEXT, nullable=False)
    chunk_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_on: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    # FIX (critical): this relationship did not exist. Document declares
    #     chunks = relationship("DocumentChunk", back_populates="document", ...)
    # and back_populates names an attribute on the *other* class, so SQLAlchemy
    # raised at mapper-configuration time -- i.e. on the first query of any
    # kind, anywhere in the app:
    #     InvalidRequestError: Mapper[DocumentChunk(DocumentChunk)] has no
    #     property 'document'.
    # (checked against sqlalchemy 2.0.)
    document = relationship("Document", back_populates="chunks")

    def __init__(
        self,
        document_id: UUID,
        chunk_id: int,
        node_id: str,
        text: str,
        # FIX: annotated `str | None` but this is a JSONB dict everywhere it is
        # used -- funcs.create_doc_chunks passes chunk.metadata, a dict.
        chunk_metadata: dict | None = None,
        created_on: datetime | str | None = None
    ):
        self.id = uuid4()
        self.document_id = document_id
        self.chunk_id = chunk_id
        self.node_id = node_id
        self.text = text
        self.chunk_metadata = chunk_metadata or {}
        # NOTE: leaving this None is fine -- an explicitly-None value still
        # lets the column default fire at flush. (checked.)
        self.created_on = datetime.fromisoformat(created_on) if isinstance(created_on, str) else created_on

    def __str__(self):
        # FIX: referenced self.metadata, which does not exist on this class --
        # the column is chunk_metadata. (`metadata` on a declarative class is
        # SQLAlchemy's MetaData object, so this printed something baffling
        # rather than failing outright.)
        return (
            f"DocumentChunk -> id:{self.id}, Document id: {self.document_id} "
            f"Chunk id: {self.chunk_id} Text: {self.text} Metadata: {self.chunk_metadata}"
        )