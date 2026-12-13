"""
Storage of uploaded files on disk.

Files are written to ``settings.UPLOAD_DIR`` under the document's id,
checked for type and size, and verified to contain extractable text before
the document is accepted. Any problem raises ``UploadRejected``, which the
API turns into a 422.
"""
import hashlib
import shutil
from pathlib import Path
from uuid import UUID

from database.config.config import settings
from funcs.extract_file_contents import SUPPORTED, ExtractionError, extract, pdf_needs_ocr


class UploadRejected(Exception):
    """The uploaded file cannot be ingested."""


def _target_dir() -> Path:
    """The upload directory, created if missing."""
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return settings.UPLOAD_DIR


def save_upload(file_obj, filename: str, document_id: UUID) -> dict:
    """Stream an upload to disk, returning path, checksum, size and extension."""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise UploadRejected(f"Unsupported file type: {suffix or '(none)'}")

    destination = _target_dir() / f"{document_id}{suffix}"
    digest = hashlib.sha256()
    size = 0

    # FIX: settings.MAX_UPLOAD_BYTES did not exist -- config.py declared it as
    # MAX_UPLOADED_FILES. AttributeError on every upload, raised mid-write with
    # a partial file already on disk. config.py now declares MAX_UPLOAD_BYTES
    # (accepting the old env name as an alias).
    limit = settings.MAX_UPLOADED_BYTES

    try:
        with destination.open('wb') as out:
            while True:
                block = file_obj.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > limit:
                    # FIX: the original called out.close() and unlinked the file
                    # while still inside the `with`, so the context manager then
                    # closed an already-closed handle, and the unlink races an
                    # open handle on Windows. Raise here and clean up outside.
                    raise UploadRejected(
                        f"File exceeds {limit // (1024 * 1024)} MB"
                    )
                digest.update(block)
                out.write(block)

        if size == 0:
            raise UploadRejected("File is empty")
    except Exception:
        destination.unlink(missing_ok=True)
        raise

    return {
        'storage_path': str(destination),
        'checksum': digest.hexdigest(),
        'size_bytes': size,
        "type": suffix.lstrip('.')
    }


def verify_extractable(path: str) -> None:
    """Fail fast at upload time rather than silently indexing an empty document."""
    p = Path(path)
    if p.suffix.lower() == '.pdf' and pdf_needs_ocr(p):
        raise UploadRejected(
            "This PDF has no text layer and needs OCR before it can be indexed"
        )
    try:
        text = extract(p)
    except ExtractionError as exc:
        raise UploadRejected(str(exc)) from exc
    if not text.strip():
        raise UploadRejected("No text could be extracted from this file")


def delete_file(path: str | None) -> None:
    """Delete a stored file if it exists; does nothing for None."""
    if path:
        Path(path).unlink(missing_ok=True)


def purge_all() -> None:
    """Delete the whole upload directory and everything in it."""
    shutil.rmtree(settings.UPLOAD_DIR, ignore_errors=True)