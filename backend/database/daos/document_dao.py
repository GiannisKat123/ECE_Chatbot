from sqlalchemy.orm import Session
from ..entities.document import Document
from typing import Final, Any
from uuid import UUID
import logging

log = logging.getLogger(__name__)

_UNSET: Final[Any] = object()


class DocumentDao:
    def create(self, session: Session, document: Document) -> Document:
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
        n_chunks: int = _UNSET
    ) -> Document | None:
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
        # This one genuinely is a list -- the annotation said `Document`.
        try:
            return session.query(Document).filter(Document.index_name == index_name).all()
        except Exception as e:
            log.exception("Error in DocumentDao.fetchDocumentIndex: %s", e)
            raise

    def fetchAll(self, session: Session) -> list[Document]:
        try:
            return session.query(Document).order_by(Document.created_on.desc()).all()
        except Exception as e:
            # FIX: the message read "fetchDofetchAllcument".
            log.exception("Error in DocumentDao.fetchAll: %s", e)
            raise

    def deleteDocument(self, session: Session, document_id: UUID) -> bool:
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