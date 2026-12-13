"""
One metadata vocabulary for every node in the index.

Parsers are written independently and name the same idea differently. Observed
in the live corpus:

    a URL          url | document_link | source_url | link | source
    what it is     course | page_title | section | firstname+lastname
    the page       page (int) | pages (list) | page_end
    the file       source | source_file        (both absolute Windows paths)

Every consumer then has to guess. `node_url` and `node_title` in indexing.py
exist only to paper over this, `_META_LABELS` is a third list of the same keys,
and the widget rendered "Έγγραφο Τμήματος" whenever a guess missed.

This module fixes the vocabulary at the point where all parsers converge, so
downstream code reads `metadata["url"]` and is done.

Applied in ingestion, after chunking and before the chunk becomes a node, so
it covers the tier-1 parsers AND the generic chunker.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

# --------------------------------------------------------------------------
# canonical keys
# --------------------------------------------------------------------------
#
# Everything not listed here survives untouched -- parser-specific fields like
# `examiners`, `ects` or `contact_hours` are still useful for the `where`
# filter and the passage header. What matters is that these seven mean exactly
# one thing everywhere.

# Where the reader can go. http(s) only: a Windows path or a bare hostname in
# an href is worse than no link.
# Order is specificity, not preference. `link` is the record's OWN page --
# a lecturer's personal page -- while `source_url` and `source` are the
# listing every record in the file shares. Ranking the listing first made all
# forty staff citations point at /didaktiko-prosopiko/, which is a link that
# answers nothing about the person the passage is about.
URL_KEYS = ("url", "link", "page_link", "personal_website", "source_url",
            "document_link")

# What the passage IS. Order matters -- a staff record has both a name and a
# lab, and the name is what identifies it.
TITLE_KEYS = ("title", "name", "page_title", "course_title", "course", "section")

# Chunker and parser bookkeeping. Correct to keep out of the prompt and out of
# the API: it is either internal (hash, index, total) or a filesystem path that
# should never have left the server.
BOOKKEEPING = frozenset({
    "hash", "index", "total", "n_chars", "n_tokens",
    "source_file", "corpus_id", "content_hash",
    "start_index", "end_index", "ctx_start", "ctx_end",
    "row_index", "n_rows", "tier", "parser", "located",
})

# `source` is the ambiguous one: the staff JSON uses it for a URL, the study
# guide for an absolute file path, and indexing.build_nodes for the index name.
# It is resolved explicitly in normalize() rather than listed above.

# Fields whose ABSENCE is itself an answer.
#
# The parsers deliberately emit these even when empty -- see the note in
# json_sources.parse_staff about "which members have no office recorded" being a
# question about absence. Then normalize() dropped them, and
# indexing._clean_metadata dropped them again, so by the time a passage reached
# the model there was no difference between "this person has no office on
# record" and "office is not a field this system knows about". Asked for
# Παλιουράς's office the model invented one; asked which members have an office
# recorded it named people who do not.
#
# Dropping the empty value is still right -- an empty string in the header costs
# tokens and reads as noise. What is kept is the NAME, collected into a single
# `fields_empty` string that survives to the prompt and tells the model the field
# exists and is blank. One key, so the cost is one short line per passage.
ABSENCE_SIGNIFICANT = (
    "office", "telephone", "email", "contact_hours", "google_scholar",
    "personal_website", "lab", "courses", "staff_rank", "staff_category",
    "room", "date", "time", "examiners", "teachers", "ects",
)


def _first(meta: dict, keys: Iterable[str]) -> Any | None:
    """First non-empty value among ``keys`` in ``meta``, or None."""
    for key in keys:
        value = meta.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _as_url(value: Any) -> str | None:
    """The value as a string if it is an http(s) URL, else None."""
    text = str(value or "").strip()
    return text if text.startswith(("http://", "https://")) else None


def _page_range(meta: dict) -> tuple[int | None, str | None]:
    """
    Collapse `page` (int), `pages` (list) and `page_end` into one number and
    one display string.

    Three keys for one fact is how "σελ. [101]" ends up rendered with the
    brackets: `pages` is a list at parse time and only becomes a string by
    accident, when scalar() joins it.
    """
    raw = meta.get("pages")
    numbers: list[int] = []

    if isinstance(raw, (list, tuple)):
        numbers = [int(p) for p in raw if str(p).strip().isdigit()]
    elif raw not in (None, ""):
        numbers = [int(p) for p in str(raw).replace("-", ",").split(",") if p.strip().isdigit()]

    for key in ("page", "page_end"):
        value = meta.get(key)
        if isinstance(value, int):
            numbers.append(value)
        elif str(value or "").strip().isdigit():
            numbers.append(int(str(value).strip()))

    if not numbers:
        return None, None

    low, high = min(numbers), max(numbers)
    return low, (str(low) if low == high else f"{low}-{high}")


def _staff_name(meta: dict) -> str | None:
    """The staff JSON stores a person as two fields and never joins them."""
    first = str(meta.get("firstname") or "").strip()
    last = str(meta.get("lastname") or "").strip()
    full = f"{first} {last}".strip()
    return full or None


def normalize(meta: dict, *, kind: str | None = None) -> dict:
    """
    Rewrite one chunk's metadata into the canonical vocabulary.

    `kind` is passed in from the Record rather than read from the dict,
    because chunk_creation stamps its own `kind: "prose"` over whatever the
    parser set -- so a guide_section and a webpage both arrive here claiming
    to be prose, and the retrieval layer's kind routing sees nothing it
    recognises.
    """
    source = meta or {}

    # Which known fields the parser emitted but left blank. Computed BEFORE the
    # strip below, because after it the information is gone -- see the note on
    # ABSENCE_SIGNIFICANT.
    empty = [
        k for k in ABSENCE_SIGNIFICANT
        if k in source and source[k] in (None, "", [], {})
    ]

    # Empties dropped here rather than only in build_nodes._clean_metadata:
    # a null `office` or an empty `courses` is absence, and carrying it means
    # every consumer has to distinguish "missing" from "present but empty".
    out = {
        k: v for k, v in source.items()
        if k not in BOOKKEEPING and v not in (None, "", [], {})
    }

    if empty:
        out["fields_empty"] = ", ".join(empty)
    else:
        out.pop("fields_empty", None)

    # -- kind ---------------------------------------------------------------
    # The parser's answer wins. "prose" is the chunker saying "I split some
    # text", which is not a record type.
    if kind:
        out["kind"] = kind
    elif out.get("kind") in (None, "", "prose"):
        out.pop("kind", None)

    # -- url ----------------------------------------------------------------
    url = _as_url(_first(out, URL_KEYS))
    if url is None:
        # Last resort: the staff JSON puts a URL in `source`, where every
        # other parser puts a file path.
        url = _as_url(out.get("source"))
    if url:
        out["url"] = url
    else:
        out.pop("url", None)
    for key in ("document_link", "source_url", "link", "page_link"):
        out.pop(key, None)

    # `source` means the index name downstream (build_nodes sets it). Drop any
    # parser value so the two cannot collide.
    if not str(out.get("source", "")).startswith(("http://", "https://")):
        if "\\" in str(out.get("source", "")) or "/" in str(out.get("source", "")):
            out.pop("source", None)
    else:
        out.pop("source", None)

    # -- title --------------------------------------------------------------
    title = _staff_name(out) or _first(out, TITLE_KEYS)
    if title:
        out["title"] = " ".join(str(title).split())

    # -- pages --------------------------------------------------------------
    page, pages = _page_range(out)
    out.pop("page_end", None)
    if page is not None:
        out["page"] = page
        out["pages"] = pages
    else:
        out.pop("page", None)
        out.pop("pages", None)

    # -- numeric fields -----------------------------------------------------
    # `semester` reaches here as 7 from one parser and "7" from the next --
    # structured._base says so explicitly and works around it with .astext.
    # The retrieval layer could not: QueryHints.infer produces ints, and
    # `"7" in (None, 7)` is False, so apply_semester_filter silently DROPPED
    # every correctly-tagged chunk whose parser happened to emit a string.
    # An excluding filter with no logging is the failure mode doc_router.py's
    # docstring calls the worst this codebase can produce.
    #
    # One canonical type, fixed at the point every parser converges. A value
    # that is not a plausible semester is dropped rather than coerced: a
    # `semester` of "όλα" is a parse error, and keeping it would put a chunk in
    # a bucket no query can name.
    for key in ("semester", "page"):
        raw = out.get(key)
        if raw in (None, ""):
            continue
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            out.pop(key, None)
            continue
        if key == "semester" and not (1 <= value <= 12):
            out.pop(key, None)
            continue
        out[key] = value

    # -- redundant normalised copies ---------------------------------------
    # course_norm / lastname_norm / courses_norm exist for matching during
    # parsing. They are the same text uppercased, so in the prompt they double
    # the token cost of the field for no gain.
    for key in ("course_norm", "courses_norm", "lastname_norm"):
        out.pop(key, None)

    # -- document_name ------------------------------------------------------
    # Never a path. If a parser left one, take the filename only.
    name = out.get("document_name")
    if name and ("\\" in str(name) or "/" in str(name)):
        out["document_name"] = Path(str(name).replace("\\", "/")).name

    return out