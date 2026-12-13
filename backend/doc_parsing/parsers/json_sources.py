"""
The scraped JSON sources: `staff.json` and `navigation_page_info_clean.json`.

Both are lists of `{id, page_context, metadata}` from the department site
scraper. Same envelope, different payload, distinguished by `metadata.kind`.

WHY EMPTY FIELDS ARE EMITTED RATHER THAN DROPPED
------------------------------------------------
staff.json writes `"office": null` for the people whose office is not
published. That null is an ANSWER: "δεν καταγράφεται γραφείο για τον/την X".

The old pipeline dropped it twice -- `metadata_schema.normalize` dropped empty
values, then `indexing._clean_metadata` dropped them again -- so by the time a
passage reached the model there was no difference between "this person has no
office on record" and "office is not a field this system knows about". Asked
for Παλιουράς's office the model invented one, lifted from the neighbouring
passage; asked which members have an office recorded, it named people who do
not.

`Record.clean_metadata` therefore keeps the KEYS in
`metadata_schema.ABSENCE_SIGNIFICANT` even when their value is empty, and
`metadata_schema.normalize` collects them into a single `fields_empty` string
that survives to the prompt. `missing_entity._blank_attribute` reads exactly
that string. This parser is the start of that chain and must not "tidy up" the
nulls.

WHY THE SCRAPE ERRORS ARE NOT REPAIRED HERE
-------------------------------------------
This corpus has known bad rows: one person carrying another's email, two
lecturers sharing a Google Scholar id. `conflicts.py` detects them at query
time and `structured.duplicates` can enumerate them with a GROUP BY. Silently
"fixing" them at ingest would mean the assistant states a value that appears
nowhere in the department's own data, which is worse than reporting the
disagreement. The right place to fix them is the department's website.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterator

from doc_parsing import grids
from doc_parsing.records import Record

log = logging.getLogger(__name__)

# ONE PARSER, TWO DOCUMENTS -- AND WHY THAT WAS WRONG
# ---------------------------------------------------
# This module used to route both scrapes itself, declaring
#
#     EXPECTED = {"staff": (5, 500), "webpage": (3, 500)}
#
# `ingestion._health` requires EVERY band to be met, and the two files are
# disjoint: staff.json holds 83 staff and no pages, the navigation scrape holds
# 76 pages and no staff. So each file failed on the other's band, was declared
# "implausible", and fell back to the general chunker -- losing exactly the
# structured metadata this parser exists to produce. Both files, every ingest.
#
# The band is per-parser, so the fix is two parsers. `staff_json` and
# `navigation_json` are thin modules over the shared code here, each scoring
# its own document and declaring only the band it can actually meet. A mixed
# file still yields both kinds; only the dominant one is health-checked.
KIND = "json_sources"

# Kept so anything importing the old name still works; the registry no longer
# lists this module.
EXPECTED = {"staff": (0, 500), "webpage": (0, 500)}

# Emitted even when null. See the module docstring.
_STAFF_FIELDS = (
    "email", "telephone", "office", "contact_hours", "personal_website",
    "google_scholar", "staff_category", "staff_rank", "lab", "courses",
)

_ENVELOPE = {"id", "metadata", "page_context"}


_STAFF_KINDS = {"staff"}
_PAGE_KINDS = {"navigation page", "webpage", "page", "navigation"}


def envelope_score(probe) -> float:
    """How much this looks like one of the department's scrape files at all."""
    if probe.suffix != ".json":
        return 0.0
    data = probe.json
    if not isinstance(data, list) or not data:
        return 0.0

    sample = data[: min(20, len(data))]
    shaped = sum(
        1 for row in sample
        if isinstance(row, dict) and _ENVELOPE & set(row) and "metadata" in row
    )
    if not shaped:
        return 0.0
    return 0.6 * (shaped / len(sample))


def kind_share(probe, wanted: set[str]) -> float:
    """The fraction of sampled rows whose metadata.kind is one of `wanted`."""
    data = probe.json
    if not isinstance(data, list) or not data:
        return 0.0
    sample = [row for row in data[: min(40, len(data))] if isinstance(row, dict)]
    if not sample:
        return 0.0
    hits = sum(
        1 for row in sample
        if str((row.get("metadata") or {}).get("kind", "")).strip().lower() in wanted
    )
    return hits / len(sample)


def score(probe) -> float:
    """Kept for the old single-parser behaviour; the registry uses the two below."""
    base = envelope_score(probe)
    if not base:
        return 0.0
    share = max(kind_share(probe, _STAFF_KINDS), kind_share(probe, _PAGE_KINDS))
    return base + 0.4 * (1.0 if share else 0.0)


def parse(path: str | Path) -> Iterator[Record]:
    """
    Parse a scraped-site JSON file (a list of rows) into Records.

    Each row becomes a 'staff' or 'webpage' Record depending on its
    ``metadata.kind``; rows without usable content are skipped.

    Raises:
        ValueError: if the file does not contain a JSON list.
    """
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: expected a list of records")

    counts: dict[str, int] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        record = _record(row, path.name)
        if record is None:
            continue
        counts[record.kind] = counts.get(record.kind, 0) + 1
        yield record

    log.info("%s: %s", path.name,
             ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing")


def _record(row: dict, filename: str) -> Record | None:
    """
    Turn one JSON row into a Record: staff rows via ``_staff``, everything else via ``_webpage``.
    """
    metadata_in: dict[str, Any] = row.get("metadata") or {}
    context = grids.flatten(row.get("page_context") or "")
    kind = str(metadata_in.get("kind", "")).strip().lower()

    if kind == "staff":
        return _staff(metadata_in, context, filename)
    return _webpage(metadata_in, context, filename)


def _staff(metadata_in: dict, context: str, filename: str) -> Record | None:
    """Build a 'staff' Record for one person; None if no name can be found."""
    name = grids.flatten(metadata_in.get("name") or "")
    if not name:
        # staff.json also splits the name in two on some rows.
        parts = [metadata_in.get("firstname"), metadata_in.get("lastname")]
        name = grids.flatten(" ".join(str(p) for p in parts if p))
    if not name:
        return None

    metadata: dict[str, Any] = {
        "kind": "staff",
        "name": name,
        "title": name,
        # `link` before `source`: metadata_schema.URL_KEYS ranks the record's
        # OWN page above the listing every record in the file shares, because
        # ranking the listing first made all forty staff citations point at
        # /didaktiko-prosopiko/, which answers nothing about the person.
        "link": metadata_in.get("link") or "",
        "source_document": filename,
    }
    for field in _STAFF_FIELDS:
        value = metadata_in.get(field)
        metadata[field] = "" if value is None else value

    # Kept because it is genuinely answerable material -- "ποιος διευθύνει το
    # Εργαστήριο X", "με τι ασχολείται ο X" were unanswerable while this prose
    # went unindexed. structured.FILTERABLE lists these keys for the same run.
    for field in ("subject_area", "directs_lab", "research_interests",
                  "education", "teaching_status"):
        if metadata_in.get(field):
            metadata[field] = metadata_in[field]

    lines = [name + "."]
    if metadata.get("staff_rank"):
        lines.append(f"Βαθμίδα: {metadata['staff_rank']}.")
    if metadata.get("staff_category"):
        lines.append(f"Κατηγορία: {metadata['staff_category']}.")
    if metadata.get("lab"):
        lines.append(f"Εργαστήριο/Τομέας: {metadata['lab']}.")
    if metadata.get("email"):
        lines.append(f"Email: {metadata['email']}.")
    if metadata.get("telephone"):
        lines.append(f"Τηλέφωνο: {metadata['telephone']}.")
    if metadata.get("office"):
        lines.append(f"Γραφείο: {metadata['office']}.")
    if metadata.get("contact_hours"):
        lines.append(f"Ώρες συνεργασίας: {metadata['contact_hours']}.")
    if context and context.replace("\n", " ") not in " ".join(lines):
        lines.append(context)

    return Record(
        kind="staff",
        text=" ".join(lines),
        metadata=metadata,
        source_url=metadata.get("link") or metadata_in.get("source") or None,
    )


def _webpage(metadata_in: dict, context: str, filename: str) -> Record | None:
    """
    Build a 'webpage' Record from a page's title, URL and text; None if the page has no text.
    """
    if not context:
        return None
    title = grids.flatten(
        metadata_in.get("title") or metadata_in.get("page_title") or ""
    )
    url = (metadata_in.get("page_link") or metadata_in.get("url")
           or metadata_in.get("link") or "")

    metadata = {
        "kind": "webpage",
        "title": title or "Σελίδα Τμήματος",
        "url": url,
        "source_document": filename,
        "content_type": "website",
    }
    text = f"{title}\n{context}" if title else context
    return Record(kind="webpage", text=text, metadata=metadata,
                  source_url=url or None)