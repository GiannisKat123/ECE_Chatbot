"""ORM entity for uploaded documents (``Document`` table) and their ingestion status."""
from datetime import datetime, timezone
from enum import Enum
from uuid import UUID, uuid4
from sqlalchemy import TEXT, BigInteger, Boolean, DateTime, Integer, ForeignKey
from sqlalchemy.dialects.postgresql import UUID as pgUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..config.connection_engine import declarativeBase


class DocumentStatus(str, Enum):
    """
    Ingestion lifecycle of a document.

    PENDING (uploaded, waiting) -> PROCESSING (being chunked and embedded) ->
    READY (searchable) or FAILED (``error_message`` says why).
    """
    PENDING = 'pending'
    PROCESSING = 'processing'
    READY = 'ready'
    FAILED = 'failed'


class Document(declarativeBase):
    """
    One uploaded file and its indexing state.

    Columns:
        name / type:           Display name and file extension.
        index_name:            Logical index the document belongs to.
        link:                  Public URL of the original, cited in answers.
        description:           Uploader's description of the document.
        storage_path:          Where the file is stored on disk.
        checksum / size_bytes: Of the stored file.
        selected:              Whether retrieval may use this document.
        status / error_message / n_chunks: Ingestion state and result.
        chunks:                Related DocumentChunk rows (deleted with it).
    """
    __tablename__ = 'Document'

    id: Mapped[UUID] = mapped_column(pgUUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(TEXT, nullable=False, index=True)
    # The source name the retriever groups by.
    index_name: Mapped[str] = mapped_column(TEXT, nullable=False, default='default', index=True)
    type: Mapped[str] = mapped_column(TEXT, nullable=False)
    link: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    # Unknown at construction: save_upload needs the id to name the file.
    storage_path: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    checksum: Mapped[str | None] = mapped_column(TEXT, nullable=True, index=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(TEXT, nullable=False, default=DocumentStatus.PENDING.value)
    error_message: Mapped[str | None] = mapped_column(TEXT, nullable=True)
    n_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_on: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    # FIX: was nullable=False, but the upload route stores an empty description
    # as None ("no description"), so every upload without one failed with an
    # IntegrityError (503) and left the saved file on disk. Existing databases
    # need: ALTER TABLE "Document" ALTER COLUMN description DROP NOT NULL;
    description: Mapped[str | None] = mapped_column(TEXT, nullable=True)

    # back_populates names DocumentChunk.document -- the attribute, not the class.
    # That attribute did NOT exist until now; see the fix in chunk.py. Without it
    # SQLAlchemy failed mapper configuration on the first query anywhere in the app.
    chunks = relationship(
        "DocumentChunk", back_populates="document",
        cascade="all, delete-orphan", passive_deletes=True,
    )

    def __init__(
        self,
        name: str,
        type: str,
        description: str | None = None,
        index_name: str = 'default',
        link: str | None = None,
        storage_path: str | None = None,
        checksum: str | None = None,
        size_bytes: int | None = None,
        selected: bool = True,
        created_on: datetime | str | None = None,
    ):
        """Create a new document in PENDING state with zero chunks."""
        self.id = uuid4()
        self.name = name
        self.type = type
        self.index_name = index_name
        self.link = link
        self.storage_path = storage_path
        self.checksum = checksum
        self.size_bytes = size_bytes
        self.selected = selected
        self.status = DocumentStatus.PENDING.value
        self.n_chunks = 0
        self.created_on = (
            datetime.fromisoformat(created_on) if isinstance(created_on, str) else created_on
        )
        self.updated_on = self.created_on
        self.description = description

    def __repr__(self) -> str:
        """Id, name and status, for logs and debugging."""
        return f"<Document id={self.id} name={self.name} status={self.status}>"