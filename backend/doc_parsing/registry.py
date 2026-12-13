"""
Choosing a parser by looking inside the document.

WHY NOT FILENAMES
-----------------
The files this corpus is built from are called `jan2026_v3.pdf`,
`monasept2026_v1__1_.pdf`, `zigasept2026_v1__1_.pdf`, `earino202526.pdf` and
`Ωρολόγιο_πρόγραμμα_προπτυχιακών_μαθημάτων_χειμερινού_εξαμήνου_2025-26_v3.pdf`.
Two of those are the same document type under names that share no substring;
one is a copy-of-a-copy suffix from a browser download. They are re-issued
every term with a new name, a new version suffix, and occasionally a new
naming convention entirely, by an administrator who has no reason to know that
a RAG pipeline is pattern-matching on it.

A filename rule would work until the next term and then fail silently: the
document indexes through the generic chunker, loses `semester`, `date`,
`room` and `examiners`, and the only symptom is that the assistant stops
answering questions about exams. That is precisely the quiet failure
`ingestion._health` was written to catch AFTER the fact.

So routing reads the document. Each parser scores a probe of it from 0 to 1
and the highest score above THRESHOLD wins.

HOW A PARSER SCORES
-------------------
Scores are built from evidence that survives redesign:

  * vocabulary in the first page ("ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΕΩΝ")
  * the ROLES its table headers resolve to, via table_fields._ALIASES --
    a table with date + course + examiner columns is an exam schedule
    whatever those columns are called and in whatever order they appear
  * shape (one wide table per page vs a hundred pages of prose)

No single signal is decisive, so a redesign that removes one still routes. A
redesign that removes all of them routes to the generic parser, which is the
correct outcome: degraded metadata, document still searchable.

ADDING A PARSER
---------------
Write a module in `parsers/` exposing:

    KIND      str, a short name for logs
    EXPECTED  {record_kind: (low, high)} -- the health band ingestion._health
              reads. Set it from a real run and keep it tight; this is the
              only thing that catches a parser which still runs but has
              stopped seeing most of its document.
    score(probe) -> float
    parse(path) -> Iterable[Record]

then add it to PARSERS below. Nothing else changes.

A scorer that only makes sense for one format should say so on its first
line -- `if probe.suffix != ".pdf": return 0.0`. `probe.text` is Docling's
markdown export, so a spreadsheet full of the right vocabulary really can
score on a parser written for a PDF, and routing there produces a parser
exception rather than a useful record.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Callable

from doc_parsing import grids, loader

log = logging.getLogger(__name__)

# Below this, no parser is confident enough and the document goes to the
# generic parser. Deliberately not high: a tier-1 parser that guesses wrong
# still degrades to `generic_chunks` inside ingestion.build_chunks, via either
# the exception path or the EXPECTED health band. A parser that never runs
# degrades nothing and helps nobody.
THRESHOLD = 0.45

# How much of the text a scorer sees. Enough for the masthead and the first
# table of a 133-page guide, small enough that scoring is not itself a cost.
PROBE_CHARS = 6000


@dataclass
class Probe:
    """What a scorer is allowed to look at. Built once, shared by all of them."""

    path: Path
    document: Any = None                 # DoclingDocument, or None
    error: Exception | None = None

    @cached_property
    def suffix(self) -> str:
        """File extension, lower case."""
        return self.path.suffix.lower()

    @cached_property
    def text(self) -> str:
        """Accent-stripped upper-case text, for vocabulary tests."""
        if self.document is None:
            return ""
        try:
            raw = self.document.export_to_markdown()
        except Exception:
            return ""
        return grids.strip_accents(raw[:PROBE_CHARS]).upper()

    @cached_property
    def n_pages(self) -> int:
        """Number of pages in the converted document (0 if not converted)."""
        if self.document is None:
            return 0
        return len(getattr(self.document, "pages", {}) or {})

    @cached_property
    def tables(self) -> list:
        """Tables of the converted document ([] if not converted)."""
        if self.document is None:
            return []
        return list(getattr(self.document, "tables", []) or [])

    @cached_property
    def header_roles(self) -> list[set[str]]:
        """The set of canonical roles each table's header resolves to."""
        out: list[set[str]] = []
        for table in self.tables[:12]:
            rows = grids.table_grid(table)
            index = grids.header_row(rows)
            if index is None:
                out.append(set())
                continue
            out.append(set(grids.role_columns(rows[index])))
        return out

    @cached_property
    def json(self) -> Any:
        """The file parsed as JSON if it is a .json file, else None."""
        if self.suffix != ".json":
            return None
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def has_all(self, *needles: str) -> bool:
        """
        True if every phrase appears in the document text (accent- and case-insensitive).
        """
        return all(grids.strip_accents(n).upper() in self.text for n in needles)

    def has_any(self, *needles: str) -> bool:
        """
        True if at least one phrase appears in the document text (accent- and case-insensitive).
        """
        return any(grids.strip_accents(n).upper() in self.text for n in needles)

    def tables_with_roles(self, *roles: str) -> int:
        """Number of tables whose header contains all the given column roles."""
        wanted = set(roles)
        return sum(1 for found in self.header_roles if wanted <= found)


@dataclass
class Route:
    """
    The parser chosen for a document.

    Attributes:
        tier:   1 for a specialised parser, 2 for the generic fallback.
        name:   Parser name.
        parser: The parse function, or None for the generic path.
        score:  Confidence of the winning parser.
        scores: Every parser's score, for diagnostics.
    """
    tier: int
    name: str
    parser: Callable | None = None
    score: float = 0.0
    scores: dict[str, float] = field(default_factory=dict)


def _parsers() -> list:
    """Imported lazily so a broken parser cannot break app startup."""
    from doc_parsing.parsers import (
        course_timetable,
        exam_schedule,
        navigation_json,
        regulation_table,
        staff_json,
        study_guide,
        weekly_timetable,
    )
    # staff_json and navigation_json rather than the json_sources module they
    # share: the EXPECTED health band is per-parser, and one parser covering
    # both scrapes declared bands neither file could meet on its own.
    #
    # weekly_timetable and course_timetable for a different reason: they read
    # the same facts from two documents laid out differently -- a day/hour
    # matrix and one small table per course -- and emit the same
    # `timetable_course` records. Neither can score the other's document, so
    # ordering between them does not matter, but both must be listed or the
    # per-course file falls to the generic chunker on 0.40.
    return [exam_schedule, weekly_timetable, course_timetable, study_guide,
            regulation_table, staff_json, navigation_json]


def _generic_parser() -> Callable | None:
    """
    The tier-2 parser, imported at the point of use.

    Lazy for the same reason `_parsers()` is. `parsers.generic` reaches
    `doc_parsing.loader`, which reaches Docling; a module that fails while
    EXECUTING would otherwise make this registry unimportable and take every
    ingest down with it, including the tier-1 routes that never touch it.

    Returns None if it cannot be imported. `ingestion.build_chunks` already
    treats a parser of None as "use ingestion.generic_chunks", so the cost is
    degraded metadata on tier-2 documents rather than a failed ingest.
    """
    try:
        from doc_parsing.parsers import generic
    except Exception:
        log.exception("Generic parser unavailable; tier 2 falls back to the "
                      "size-based chunker")
        return None
    return generic.parse


def build_probe(path: Path) -> Probe:
    """
    Build a Probe for a file, converting it with docling when the format supports it; conversion errors are not fatal.
    """
    if path.suffix.lower() not in loader.DOCLING_SUFFIXES:
        return Probe(path=path)
    try:
        return Probe(path=path, document=loader.load(path))
    except Exception as exc:
        # Not fatal. A document docling cannot convert is still a document the
        # generic chunker can read, and losing it entirely is the one outcome
        # worse than losing its metadata.
        log.warning("docling could not convert %s (%s); routing without it",
                    path.name, exc)
        return Probe(path=path, error=exc)


def pick_route(path: str | Path) -> Route:
    """
    The parser for this document, or the tier-2 generic parser.

    `funcs.ingestion.build_chunks` reads `route.parser` to parse and
    `route.tier` only to decide whether the EXPECTED health band applies.

    FIX: tier 2 used to be returned with `parser=None`, and this docstring said
    a tier-2 Route needs none. build_chunks treats a missing parser as "use
    ingestion.generic_chunks", so EVERY document that reached tier 2 -- every
    spreadsheet, every JSON, every PDF and Word file without a specialised
    parser -- went to the size-based splitter instead. None of them ever
    produced a table row record, a section stack or a page number, and the only
    trace was one warning line per ingest.
    """
    path = Path(path)
    probe = build_probe(path)

    scores: dict[str, float] = {}
    best = None
    best_score = 0.0

    for module in _parsers():
        try:
            value = float(module.score(probe))
        except Exception:
            log.exception("Scorer %s raised on %s; treating as 0",
                          module.__name__, path.name)
            value = 0.0
        value = max(0.0, min(1.0, value))
        scores[getattr(module, "KIND", module.__name__)] = round(value, 3)
        if value > best_score:
            best, best_score = module, value

    if best is None or best_score < THRESHOLD:
        log.info("%s -> generic parser (best score %.2f: %s)",
                 path.name, best_score, scores)
        return Route(tier=2, name="generic", parser=_generic_parser(),
                     score=best_score, scores=scores)

    log.info("%s -> %s (%.2f) %s", path.name, best.KIND, best_score, scores)
    return Route(tier=1, name=best.KIND, parser=best.parse,
                 score=best_score, scores=scores)