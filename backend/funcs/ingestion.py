"""
Ingestion routing: one uploaded file -> a list of Chunks.

This is the join between the two halves of the system that were built
separately. `doc_parsing/` holds parsers that understand specific documents --
an exam timetable, the study guide, the staff JSON -- and emit `Record`s
carrying the metadata retrieval actually filters on (`kind`, `semester`,
`date`, `course_code`). `chunk_creation.py` holds a general-purpose chunker
that understands no document in particular but handles anything.

Before this module existed, ingestion went straight to the general chunker, so
nothing ever set `semester` or `kind` -- and `QueryHints`, `_KIND_HINTS`,
`apply_semester_filter` and `DateAwarePostProcessor` in the retrieval layer
were all live code operating on metadata that was never populated. They ran,
found nothing to filter on, and passed everything through.

Routing, in order:

  tier 1, atomic kind    -> one Chunk per Record, never split
  tier 1, prose kind     -> Record text split by the configured chunker,
                            with the Record's metadata carried onto each piece
  tier 2 (catch-all)     -> straight to the configured chunker

The atomic set comes from settings.atomic_kinds. An exam slot or a curriculum
row is already the smallest unit that answers anything; splitting one produces
two fragments that each answer nothing.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from database.config.config import settings
from database.entities.chunking_config import ChunkStrategy, ChunkingConfig
from funcs.metadata_schema import normalize as normalize_metadata
from funcs.chunk_creation import (
    Chunk,
    chunk_document,
    chunk_document_by_chars,
    chunk_text,
)

log = logging.getLogger(__name__)


def _chunk_kwargs(config: ChunkingConfig) -> dict:
    """Map the stored config onto the chunker's keyword names."""
    overlap = config.overlap or 0
    if config.strategy == ChunkStrategy.CHAR.value:
        return {
            "max_chars": config.max_num,
            "min_chars": config.min_num,
            "overlap_chars": overlap,
        }
    if config.strategy == ChunkStrategy.TOKEN.value:
        return {
            "max_tokens": config.max_num,
            "min_tokens": config.min_num,
            "overlap_tokens": overlap,
        }
    raise ValueError(f"Unknown chunking strategy: {config.strategy!r}")


def generic_chunks(path: Path, config: ChunkingConfig) -> list[Chunk]:
    """
    The general chunker, honouring the admin's settings.

    char and token take different keyword names and passing the wrong pair
    raises TypeError inside chunk_text rather than here, which is why the
    mapping is centralised.
    """
    kwargs = _chunk_kwargs(config)
    chunks = (
        chunk_document_by_chars(path, **kwargs)
        if config.strategy == ChunkStrategy.CHAR.value
        else chunk_document(path, **kwargs)
    )
    # No Record here, so no kind to restore -- but the absolute paths the
    # chunker writes into `source` and `source_file` must not reach the index
    # either. They end up in the prompt and in the public API otherwise.
    for chunk in chunks:
        chunk.metadata = normalize_metadata(chunk.metadata)
    return chunks


def _record_to_chunks(record, config: ChunkingConfig, source: str) -> list[Chunk]:
    """
    One parsed Record becomes one Chunk, or several if it is long prose.

    clean_metadata() drops empties and flattens lists to strings, which is
    what both the vector store and DocumentChunk.chunk_metadata need. Doing it
    here means the same dict reaches the index and the database.
    """
    metadata = record.clean_metadata()
    metadata.setdefault("kind", record.kind)
    if record.source_url:
        metadata.setdefault("url", record.source_url)
    if record.page is not None:
        metadata.setdefault("pages", [record.page])

    if record.kind in settings.atomic_kinds:
        return [Chunk(text=record.text, metadata=normalize_metadata(metadata, kind=record.kind))]

    # Prose: split, but every piece keeps the Record's metadata so a fragment
    # of a study-guide section is still tagged with its section and year.
    kwargs = _chunk_kwargs(config)
    if config.strategy == ChunkStrategy.CHAR.value:
        # chunk_text is token-based; approximate characters at ~4 per token so
        # a char-configured install still gets roughly the size it asked for.
        kwargs = {
            "max_tokens": max(1, kwargs["max_chars"] // 4),
            "min_tokens": max(1, kwargs["min_chars"] // 4),
            "overlap_tokens": max(0, kwargs["overlap_chars"] // 4),
        }

    pieces = chunk_text(
        record.text,
        source=source,
        extra_metadata=metadata,
        **kwargs,
    )
    if not pieces:
        # A section shorter than min_tokens comes back empty. Dropping it
        # loses the record entirely, which is worse than an undersized chunk.
        return [Chunk(text=record.text, metadata=normalize_metadata(metadata, kind=record.kind))]

    # record.kind is passed explicitly because chunk_text stamps its own
    # `kind: "prose"` over whatever the parser set. Without this a
    # guide_section and a webpage both reach the index as "prose", and every
    # kind-aware path -- _KIND_HINTS routing, atomic_kinds, the `where`
    # filter -- stops seeing anything it recognises.
    for piece in pieces:
        piece.metadata = normalize_metadata(piece.metadata, kind=record.kind)
    return pieces


def _health(route, records: list) -> list[str]:
    """
    Does a tier-1 parser's output look like the document it was written for?

    Each tier-1 parser declares `EXPECTED = {kind: (low, high)}`. The parser
    already logs when it falls outside its band -- this reads the same contract
    so the pipeline can act on it.

    The failure this exists for is the quiet one. A parser that raises, or
    returns nothing, is already handled below. A parser whose document was
    re-laid-out next year keeps running, keeps producing records, and the counts
    collapse: 12 curriculum rows instead of 328, or 3 exams instead of 133.
    Nothing errors. The corpus is simply missing most of itself, and the only
    symptom is the assistant saying it cannot find things.

    Returns a list of complaints; empty means healthy.
    """
    module = sys.modules.get(getattr(route.parser, "__module__", ""), None)
    expected: dict[str, tuple[int, int]] = getattr(module, "EXPECTED", {}) or {}
    if not expected:
        return []

    counts: dict[str, int] = {}
    for record in records:
        kind = getattr(record, "kind", None) or "?"
        counts[kind] = counts.get(kind, 0) + 1

    problems: list[str] = []
    for kind, (low, high) in expected.items():
        got = counts.get(kind, 0)
        if not low <= got <= high:
            problems.append(f"{kind}: {got} (expected {low}-{high})")
    return problems


def build_chunks(document_path: str, config: ChunkingConfig) -> list[Chunk]:
    """
    Parse and chunk one uploaded file.

    Falls back to the general chunker on any parser failure. A specific parser
    breaking on an unexpected layout should degrade the metadata, not lose the
    document -- an unindexed document is indistinguishable to a user from an
    answer that does not exist.
    """
    path = Path(document_path)

    try:
        from doc_parsing.registry import pick_route
    except Exception:
        # Exception, not ImportError. A module that fails while EXECUTING --
        # `settings.DOC_BACKEND` missing at import time in loader.py, say --
        # raises AttributeError from this `from ... import`, which ImportError
        # does not catch, so the whole ingest died where it was meant to
        # degrade. exc_info because "doc_parsing is unavailable" without the
        # reason is a dead end.
        log.warning("doc_parsing is unavailable; using the general chunker",
                    exc_info=True)
        return generic_chunks(path, config)

    route = pick_route(path)

    # New registries return the Docling generic parser for tier 2. Keep this
    # guard for old registries and partially deployed workers.
    if route.parser is None:
        log.warning("%s -> legacy general chunker (%s has no parser)",
                    path.name, route.name)
        return generic_chunks(path, config)

    try:
        records = list(route.parser(str(path)))
    except Exception:
        log.exception(
            "Parser %s failed on %s; falling back to the general chunker",
            route.name, path.name,
        )
        return generic_chunks(path, config)

    if not records:
        log.warning(
            "Parser %s produced no records for %s; falling back",
            route.name, path.name,
        )
        return generic_chunks(path, config)

    # The parser ran and produced something. Is that something plausible?
    # Health bands apply only to specialised parsers, not the catch-all.
    problems = _health(route, records) if route.tier == 1 else []
    if problems:
        mode = str(getattr(settings, "TIER1_FALLBACK", "auto") or "auto").lower()
        log.error(
            "Parser %s produced implausible output for %s -- %s. "
            "The document layout has probably changed.",
            route.name, path.name, "; ".join(problems),
        )
        if mode == "never":
            log.error("TIER1_FALLBACK=never, so indexing it anyway.")
        else:
            log.error(
                "Falling back to the general chunker. The document stays "
                "searchable, but its structured metadata (semester, date, "
                "course code) is gone, so aggregate questions over it will "
                "stop working until the parser is updated."
            )
            chunks = generic_chunks(path, config)
            # Stamped so this is visible in the index rather than only in a log
            # line nobody reads. inspect_index.py --key fell_back_from finds it.
            for chunk in chunks:
                chunk.metadata["fell_back_from"] = route.name
                chunk.metadata["fallback_reason"] = "; ".join(problems)[:200]
            return chunks

    chunks: list[Chunk] = []
    for record in records:
        chunks.extend(_record_to_chunks(record, config, str(path)))

    kinds = sorted({c.metadata.get("kind", "?") for c in chunks})
    log.info(
        "%s -> %s: %d records, %d chunks, kinds=%s",
        path.name, route.name, len(records), len(chunks), ", ".join(kinds),
    )
    return chunks
