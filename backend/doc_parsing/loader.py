"""
One docling conversion per file, shared by routing and parsing.

WHY A CACHE IS NOT OPTIONAL HERE
--------------------------------
Routing has to look INSIDE a document to decide what it is -- see registry.py,
which scores parsers on the document's own headers rather than on its filename,
because the department renames these files every term. That means `pick_route`
and the parser it picks both need the converted document.

A docling conversion of the 133-page study guide is a layout model and a table
model over every page. Doing it twice per ingest is minutes of GPU or tens of
minutes of CPU, and `funcs.create_doc_chunks` runs inside a BackgroundTask
where nobody sees it happen. So: converted once, memoised in-process, and
written to disk as docling's own JSON so a restart or a re-index does not pay
for it again.

The cache key is the file's SHA-256, not its path or mtime. Re-uploading the
same timetable under a new name is the common case and should be free; a
genuinely edited document has a different digest and converts again.

OFFLINE OPERATION
-----------------
Docling downloads its layout and TableFormer weights from Hugging Face on first
use. A self-hosted deployment behind a firewall (which is what this is) will
fail at that download with a message about huggingface.co rather than about
docling. Set DOCLING_ARTIFACTS_PATH to a directory pre-populated with

    docling-tools models download

and the converter loads from disk instead. `warm()` exists so this failure
happens at startup, next to the embedding-model warmup, rather than during the
first ingest.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Formats we hand to docling. Anything else (json, csv, plain text) is read
# directly by its own parser or falls through to the generic chunker.
DOCLING_SUFFIXES = frozenset({
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".md", ".adoc",
})

_convert_lock = threading.Lock()


def _settings(name: str, default: Any = None) -> Any:
    """
    Read a setting from ``settings``, falling back to the environment and then ``default``.
    """
    try:
        from database.config.config import settings
    except Exception:
        return os.environ.get(name, default)
    return getattr(settings, name, os.environ.get(name, default))


def cache_dir() -> Path:
    """Directory where converted docling documents are cached (created if missing)."""
    path = Path(_settings("DOCLING_CACHE_DIR", "/tmp/docling-cache"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def digest(path: Path) -> str:
    """SHA-256 of a file's contents, read in 1 MB blocks; used as the cache key."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@lru_cache(maxsize=1)
def converter():
    """
    The process-wide DocumentConverter.

    One instance, because constructing it loads the layout and table models.
    Cached the same way and for the same reason as load_models.embed_model.
    """
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        PdfPipelineOptions,
        TableFormerMode,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions()

    # OCR off by default. Every document in this corpus has a text layer --
    # `storage.verify_extractable` rejects PDFs that do not at upload time --
    # and OCR is the single most expensive stage in the pipeline. Turn it on
    # per deployment if scanned material starts arriving.
    options.do_ocr = bool(_settings("DOCLING_OCR", False))

    # Table structure is the entire reason for using docling on this corpus.
    # The exam schedules and the weekly timetable ARE tables; a text-layer
    # extraction of them is a column-order jumble.
    options.do_table_structure = True

    # ACCURATE over FAST. The exam schedules have merged date cells spanning
    # several exam rows, and FAST mode resolves those by dropping the spans --
    # which silently reassigns every stacked row to the wrong date. That is
    # the failure ingestion._health cannot catch, because the record COUNT is
    # unchanged.
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    options.table_structure_options.do_cell_matching = True

    artifacts = _settings("DOCLING_ARTIFACTS_PATH")
    if artifacts:
        options.artifacts_path = str(artifacts)
        log.info("docling loading models from %s", artifacts)

    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )


def _cache_path(sha: str) -> Path:
    """Cache file path for a document digest."""
    return cache_dir() / f"{sha}.docling.json"


def _load_cached(sha: str):
    """Load a cached docling conversion; None if there is none or it cannot be read."""
    path = _cache_path(sha)
    if not path.exists():
        return None
    try:
        from docling_core.types.doc import DoclingDocument
        return DoclingDocument.load_from_json(path)
    except Exception:
        # A truncated cache entry from an interrupted write is worse than no
        # entry: it fails every ingest of that document and nothing repairs it.
        log.warning("Discarding unreadable docling cache entry %s", path,
                    exc_info=True)
        path.unlink(missing_ok=True)
        return None


def _store(sha: str, document) -> None:
    """Save a docling conversion to the cache atomically; failures are only logged."""
    path = _cache_path(sha)
    temporary = path.with_suffix(".partial")
    try:
        document.save_as_json(temporary)
        temporary.replace(path)          # atomic, so a crash cannot half-write
    except Exception:
        log.warning("Could not cache docling output for %s", sha, exc_info=True)
        temporary.unlink(missing_ok=True)


_memory: dict[str, Any] = {}


def load(path: str | Path):
    """
    The DoclingDocument for `path`, converting only if it is not already cached.

    Raises on conversion failure. Callers that must degrade rather than fail --
    `registry.pick_route` is one -- catch it themselves; `funcs.ingestion`
    already falls back to the general chunker on any parser exception.
    """
    path = Path(path)
    if path.suffix.lower() not in DOCLING_SUFFIXES:
        raise ValueError(f"{path.suffix!r} is not a docling input format")

    sha = digest(path)
    if sha in _memory:
        return _memory[sha]

    cached = _load_cached(sha)
    if cached is not None:
        _memory[sha] = cached
        log.info("docling cache hit for %s", path.name)
        return cached

    # Serialised: the models are not cheap to run concurrently and ingestion
    # can overlap a query-time routing call.
    with _convert_lock:
        if sha in _memory:
            return _memory[sha]

        log.info("Converting %s with docling (this is the slow path)", path.name)
        result = converter().convert(str(path))

        from docling.datamodel.base_models import ConversionStatus
        if result.status not in (ConversionStatus.SUCCESS,
                                 ConversionStatus.PARTIAL_SUCCESS):
            raise RuntimeError(
                f"docling could not convert {path.name}: {result.status}"
            )
        if result.status is ConversionStatus.PARTIAL_SUCCESS:
            # Worth an error-level line: a partially converted timetable looks
            # exactly like a correctly converted one with fewer rows, which is
            # the failure ingestion._health was written to catch downstream.
            log.error("docling PARTIAL_SUCCESS on %s -- some pages did not "
                      "convert; record counts will be short", path.name)

        document = result.document
        _memory[sha] = document

    _store(sha, document)
    return document


def warm() -> None:
    """
    Force the docling models to load.

    Called from the warmup stage list so that a missing DOCLING_ARTIFACTS_PATH
    fails at startup with a readable message, rather than during the first
    upload with a Hugging Face traceback nobody can act on.
    """
    converter()


def clear() -> None:
    """Drop the in-process cache. Used by tests."""
    _memory.clear()