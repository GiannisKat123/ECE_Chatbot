from sqlalchemy.orm import Session
from sqlalchemy import delete, func, select
from ..entities.chunk import DocumentChunk
from uuid import UUID
import logging

log = logging.getLogger(__name__)


class DocumentChunkDao:
    def create(self, session: Session, document_chunk: DocumentChunk) -> DocumentChunk:
        try:
            session.add(document_chunk)
            session.flush()
            return document_chunk
        except Exception as e:
            log.exception("Error in DocumentChunkDao.create: %s", e)
            raise

    def bulkCreate(self, session: Session, chunks: list[DocumentChunk]) -> int:
        session.add_all(chunks)
        session.flush()
        return len(chunks)

    def updateChunk(self, session: Session, chunk_id: UUID, text: str, chunk_metadata: dict) -> DocumentChunk | None:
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
        try:
            res = session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            session.flush()
            return res.rowcount
        except Exception as e:
            log.exception("Error in DocumentChunkDao.deleteChunks: %s", e)
            raise

    def countByDocument(self, session: Session, document_id: UUID) -> int:
        try:
            # FIX: loaded every chunk row into memory just to call len() on it.
            return session.execute(
                select(func.count(DocumentChunk.id)).where(DocumentChunk.document_id == document_id)
            ).scalar_one()
        except Exception as e:
            log.exception("Error in DocumentChunkDao.countByDocument: %s", e)
            raise

    def fetchNodeIds(self, session: Session, document_id: UUID) -> list[str]:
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