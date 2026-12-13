"""
Data access for uploaded documents.

A ``Document`` row describes one uploaded file: its name, logical index,
storage location, checksum, whether it is selected for retrieval, and its
ingestion ``status`` (pending -> processing -> ready | failed).

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy.orm import Session
from ..entities.document import Document
from typing import Final, Any
from uuid import UUID
import logging

log = logging.getLogger(__name__)

# Sentinel meaning "argument not given". Lets updateDocument tell "leave this
# field alone" apart from an explicit None (which clears nullable fields).
_UNSET: Final[Any] = object()


class DocumentDao:
    """Reads and writes ``Document`` rows."""
    def create(self, session: Session, document: Document) -> Document:
        """
        Insert a document and flush, so server defaults (timestamps) are filled.

        Returns:
            The same ``Document`` instance, now persisted.
        """
        try:
            session.add(document)
            # FIX: no flush, so the caller got an object with no database
            # round-trip behind it -- server-side defaults (created_on,
            # updated_on) were still None when the route serialised it.
            session.flush()
            return document
        except Exception as e:
            log.exception("Error in DocumentDao.create: %s", e)
            raise

    def updateDocument(
        self,
        session: Session,
        document_id: UUID,
        *,
        name: str = _UNSET,
        index_name: str = _UNSET,
        type: str = _UNSET,
        link: str = _UNSET,
        storage_path: str = _UNSET,
        checksum: str = _UNSET,
        size_bytes: int = _UNSET,
        selected: bool = _UNSET,
        status: str = _UNSET,
        error_message: str = _UNSET,
        n_chunks: int = _UNSET,
        # FIX: DocUpdate accepts `description` and funcs.update_doc forwards it
        # here, so PATCH /documents/{id} with a description raised TypeError (500).
        description: str | None = _UNSET,
    ) -> Document | None:
        """
        Partially update a document.

        Only the keyword arguments actually passed are written; anything left at
        the ``_UNSET`` default is untouched. Passing None for a nullable field
        (``link``, ``error_message``, ...) clears it; passing None for a NOT NULL
        field (``n_chunks``, ``status``, ``name``, ``index_name``, ``type``,
        ``selected``) is ignored.

        Args:
            document_id: Primary key of the document.

        The remaining keyword arguments are the columns to change (see the
        signature).

        Returns:
            The updated ``Document``, or None if the id does not exist.
        """
        try:
            doc = session.query(Document).filter(Document.id == document_id).one_or_none()
            if doc is None:
                return None
            changes = {
                "name": name,
                "index_name": index_name,
                "type": type,
                "link": link,
                "storage_path": storage_path,
                "checksum": checksum,
                "size_bytes": size_bytes,
                "selected": selected,
                "status": status,
                "error_message": error_message,
                "n_chunks": n_chunks,
                "description": description,
            }

            for field, value in changes.items():
                if value is _UNSET:
                    continue
                # FIX: funcs.set_doc_status passes n_chunks=None when it is only
                # changing the status. n_chunks is NOT NULL, so writing None
                # raised IntegrityError on every status transition -- including
                # the 'processing' write at the very start of ingestion.
                # An explicit None on a non-nullable column means "leave alone".
                if value is None and field in ("n_chunks", "status", "name", "index_name", "type", "selected"):
                    continue
                setattr(doc, field, value)

            # FIX (critical): this said `session.flsuh()`. AttributeError on
            # every document update -- status changes, selection toggles,
            # chunk counts, the lot.
            session.flush()
            return doc
        except Exception as e:
            log.exception("Error in DocumentDao.updateDocument: %s", e)
            raise

    def fetchDocument(self, session: Session, document_id: UUID) -> Document | None:
        """
        Fetch one document by id.

        Returns:
            The ``Document``, or None if it does not exist.
        """
        # FIX: ended in `.all()`, returning a list. Callers do
        # `if doc is None: raise 404` -- a list is never None, so a missing
        # document produced [] which then failed response_model validation as a
        # 500 instead of a clean 404. And funcs.create_doc_chunks did
        # `doc.storage_path` on it -> AttributeError.
        try:
            return session.query(Document).filter(Document.id == document_id).one_or_none()
        except Exception as e:
            log.exception("Error in DocumentDao.fetchDocument: %s", e)
            raise

    def fetchDocumentIndex(self, session: Session, index_name: str) -> list[Document]:
        """All documents that belong to the logical index ``index_name``."""
        # This one genuinely is a list -- the annotation said `Document`.
        try:
            return session.query(Document).filter(Document.index_name == index_name).all()
        except Exception as e:
            log.exception("Error in DocumentDao.fetchDocumentIndex: %s", e)
            raise

    def fetchAll(self, session: Session) -> list[Document]:
        """All documents, newest first."""
        try:
            return session.query(Document).order_by(Document.created_on.desc()).all()
        except Exception as e:
            # FIX: the message read "fetchDofetchAllcument".
            log.exception("Error in DocumentDao.fetchAll: %s", e)
            raise

    def deleteDocument(self, session: Session, document_id: UUID) -> bool:
        """
        Delete a document; its chunks go with it through the ORM cascade.

        Vectors in the vector store are NOT removed here; the caller has to do
        that (see DocumentChunkDao.fetchNodeIds).

        Returns:
            True if the document existed and was deleted, False otherwise.
        """
        try:
            doc = session.query(Document).filter(Document.id == document_id).one_or_none()
            if doc is None:
                return False
            # FIX (critical): this was `doc.delete(synchronize_session=False)`.
            # `.delete()` is a method on Query, not on an ORM instance, so this
            # was an AttributeError -- no document could ever be deleted. The
            # instance form is session.delete(obj), which also lets the
            # delete-orphan cascade on Document.chunks do its job.
            session.delete(doc)
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in DocumentDao.deleteDocument: %s", e)
            raise