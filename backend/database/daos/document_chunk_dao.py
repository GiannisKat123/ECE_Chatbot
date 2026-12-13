"""
Data access for document chunks.

A ``DocumentChunk`` is one indexed piece of a document: its text, its
metadata, its position (``chunk_id``) and the ``node_id`` of the matching
node in the vector store. These rows are what the admin UI's chunk viewer
shows, and their node ids are how vectors are cleaned up on delete/reindex.

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy.orm import Session
from sqlalchemy import delete, func, select
from ..entities.chunk import DocumentChunk
from uuid import UUID
import logging

log = logging.getLogger(__name__)


class DocumentChunkDao:
    """Reads and writes ``DocumentChunk`` rows."""
    def create(self, session: Session, document_chunk: DocumentChunk) -> DocumentChunk:
        """Insert a single chunk and return it."""
        try:
            session.add(document_chunk)
            session.flush()
            return document_chunk
        except Exception as e:
            log.exception("Error in DocumentChunkDao.create: %s", e)
            raise

    def bulkCreate(self, session: Session, chunks: list[DocumentChunk]) -> int:
        """
        Insert many chunks in one flush (used during ingestion).

        Returns:
            The number of chunks added.
        """
        session.add_all(chunks)
        session.flush()
        return len(chunks)

    def updateChunk(self, session: Session, chunk_id: UUID, text: str, chunk_metadata: dict) -> DocumentChunk | None:
        """
        Replace a chunk's text and metadata.

        Returns:
            The updated chunk, or None if ``chunk_id`` does not exist.
        """
        try:
            chunk = session.query(DocumentChunk).filter(DocumentChunk.id == chunk_id).one_or_none()
            if chunk is None:
                return None
            chunk.text = text
            chunk.chunk_metadata = chunk_metadata
            session.flush()
            return chunk
        except Exception as e:
            log.exception("Error in DocumentChunkDao.updateChunk: %s", e)
            raise

    def fetchDocumentChunks(self, session: Session, document_id: UUID) -> list[DocumentChunk]:
        """All chunks of a document, in document order (``chunk_id``)."""
        try:
            return (
                session.query(DocumentChunk)
                .filter(DocumentChunk.document_id == document_id)
                # FIX: no ordering, so the chunk viewer in the UI showed chunks
                # in whatever order Postgres returned them.
                .order_by(DocumentChunk.chunk_id)
                .all()
            )
        except Exception as e:
            log.exception("Error in DocumentChunkDao.fetchDocumentChunks: %s", e)
            raise

    def deleteChunks(self, session: Session, document_id: UUID) -> int:
        """
        Delete every chunk of a document with one bulk DELETE.

        Returns:
            The number of rows deleted.
        """
        try:
            res = session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            session.flush()
            return res.rowcount
        except Exception as e:
            log.exception("Error in DocumentChunkDao.deleteChunks: %s", e)
            raise

    def countByDocument(self, session: Session, document_id: UUID) -> int:
        """Number of chunks a document has, counted in SQL."""
        try:
            # FIX: loaded every chunk row into memory just to call len() on it.
            return session.execute(
                select(func.count(DocumentChunk.id)).where(DocumentChunk.document_id == document_id)
            ).scalar_one()
        except Exception as e:
            log.exception("Error in DocumentChunkDao.countByDocument: %s", e)
            raise

    def fetchNodeIds(self, session: Session, document_id: UUID) -> list[str]:
        """
        Vector-store node ids of every chunk of a document.

        Used to remove a document's vectors from the vector store when it is
        deleted or reindexed.
        """
        # FIX (critical), three bugs:
        #
        # 1. No `return` at all -- the function computed the list and then
        #    returned None.
        # 2. It filtered `DocumentChunk.id == document_id`, comparing a chunk's
        #    own primary key against a document id. Never matches.
        # 3. `list(session.execute(select(col)))` yields Row tuples, not
        #    strings; .scalars() is what unwraps them.
        #
        # Consequences: funcs.delete_doc passed node_ids=None into
        # indexing.delete_document_nodes, losing the fallback path that cleans
        # up vectors when the bulk delete fails; and funcs.create_doc_chunks saw
        # a falsy old_ids on every reindex, so it skipped the cleanup entirely
        # and left the previous generation of vectors orphaned in the store.
        # Reindexing therefore accumulated duplicate vectors silently.
        try:
            return list(
                session.execute(
                    select(DocumentChunk.node_id).where(DocumentChunk.document_id == document_id)
                ).scalars()
            )
        except Exception as e:
            log.exception("Error in DocumentChunkDao.fetchNodeIds: %s", e)
            raise