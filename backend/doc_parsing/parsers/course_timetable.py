"""
The per-course timetable: `earino_ana_mathima.docx` and its PDF export.

WHAT THIS DOCUMENT IS
---------------------
The same facts as `earino202526.pdf` turned inside out. The official file is a
day/hour matrix; this one is one small table per course:

    ┌────────────────────────────────┬─────────────────────┬─────────┐
    │ Ηλεκτρικά Κυκλώματα Ι          │ Μπεχλιούλης         │ ΒΑ      │
    ├──────────────┬────────┬────────┼─────────────────────┴─────────┤
    │ Τύπος        │ Ημέρα  │ Ώρες   │ Σημείωση                      │
    │ Θεωρία       │ Τετάρτη│ 9-11   │                               │
    │ Φροντιστήριο │ Πέμπτη │ 12-13  │                               │
    └──────────────┴────────┴────────┴───────────────────────────────┘

with `Εξάμηνο 6ο` and the κατεύθυνση printed as headings BETWEEN the tables.
58 course tables in the 2025-26 spring edition.

WHY THE GENERIC CHUNKER CANNOT DO THIS
--------------------------------------
The course, the lecturers and the room are in a row that is not the header,
and the header row below them names four different columns. `generic` emits
one record per logical data row, so every record reads "Θεωρία, Δευτέρα,
9:00–11:00" and names no course at all. Fifty-eight courses produce a few
hundred passages, none of which can answer "πότε έχω Ευφυή Έλεγχο" -- and
worse, all of which retrieve on "Δευτέρα 9:00" and say nothing.

The semester is worse still. It is printed once per group, outside every
table, so under the generic route not one of these rows knows its semester.

ONE RECORD PER COURSE
---------------------
Same unit and same `kind` as `weekly_timetable`, deliberately. This document
and the official matrix describe the same courses, so they must produce
comparable records: `funcs/conflicts.py` can only report a disagreement
between two sources if both sources reached the index in the same shape, and
`_KIND_HINTS`, `atomic_kinds` and the `where` filters are already written for
`timetable_course`.

That comparability is the point. This file is a REORGANISATION of the
official programme, not a second authority, and it says so in its own preamble
-- some lab hours in it are marked "κατά προσέγγιση" or "ανά ομάδα". Records
built from those rows carry `schedule_precision` and say so in their text, so
a disagreement with the official timetable surfaces as a disagreement rather
than as a confident wrong hour. Nothing here is silently reconciled with the
other document; that is `conflicts.py`'s job at query time.

WHY THE SEMESTER IS CARRIED FORWARD
-----------------------------------
`grids.captions_for_tables` gives each table the text items printed above it,
and `Εξάμηνο 4ο` is printed once before six tables. Only the first of the six
sees it, so the semester is carried forward until the next heading -- which is
exactly what the document means by printing it once.

The risk that creates is worth naming: if a heading is lost in conversion, the
courses under it inherit the PREVIOUS semester and the error is invisible.
`_semester_in` therefore matches the heading anywhere in the caption rather
than requiring the caption to be exactly "Εξάμηνο 4ο" (the PDF export glues it
onto the last cell above it), and `parse` logs an error when a document this
size yields fewer than two distinct semesters. Prefer the .docx to the .pdf
for ingest: there the headings are real Heading 1/2 items and cannot be glued
to anything.

WHAT IS NOT EXTRACTED
---------------------
The Σημείωση column is a mixed bag -- "ΚΥΠΕΣ ΙΙ" (a room), "Τσιγγελής" (a
lecturer), "κατά προσέγγιση" (a caveat) -- with nothing in the cell to say
which. It is kept verbatim against its own session and is never promoted to
`room` or `teachers`. Guessing there would put a caveat in a room filter.

Neither is a course code inferred by matching the title against the study
guide. That would be cross-document inference performed at ingest, where
nothing downstream can see it or disagree with it.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, loader
from doc_parsing.records import Record

# The matrix parser owns the vocabulary these two documents share: weekday
# names, weekday order and printed labels, the hour-range regex and its
# normalised output, and the χειμερινό/εαρινό test. Reused rather than restated so that a course
# parsed from both documents produces the same "ΔΕΥΤΕΡΑ" and the same
# "09:00-11:00", which is what makes the two comparable at all.
from doc_parsing.parsers import weekly_timetable as matrix

log = logging.getLogger(__name__)

KIND = "course_timetable"

# 58 course tables in the 2025-26 spring edition. The floor is what matters: a
# redesign that leaves the parser reading only the first block should trip
# `ingestion._health`, and a department that adds electives should not.
EXPECTED = {"timetable_course": (20, 300)}

# The session header. Recognised by the words it prints, not by position:
# these are the only four columns and they have not changed, but the block
# header ABOVE them means the header is never row 0 and a positional rule
# would read the course title as a column name.
_HEADER_ROLES: dict[str, tuple[str, ...]] = {
    "type": ("ΤΥΠΟΣ", "ΕΙΔΟΣ"),
    "day": ("ΗΜΕΡΑ", "ΜΕΡΑ"),
    "hours": ("ΩΡΕΣ", "ΩΡΑ", "ΩΡΑΡΙΟ"),
    "note": ("ΣΗΜΕΙΩΣΗ", "ΠΑΡΑΤΗΡΗΣΕΙΣ", "ΣΧΟΛΙΟ"),
}

_SEMESTER_RE = re.compile(r"ΕΞΑΜΗΝΟ\s*(\d{1,2})\s*Ο?\b")
# Stems, because the department pluralises: "ΚΑΤΕΥΘΥΝΣΕΙΣ ΕΞΥΠΝΑ ΔΙΚΤΥΑ...".
# Matching the singular noun missed every ΣΗΕ page, and since the track is
# carried forward those courses were labelled with the track of the page
# before them -- confidently, and with no record count to show it.
_TRACK_RE = re.compile(r"(ΚΑΤΕΥΘΥΝΣ|ΤΟΜΕΑ)")
_YEAR_RE = re.compile(r"\b(20\d{2})\s*[-–—/]\s*(20\d{2})\b")

# A session whose hours the document itself does not stand behind.
_APPROXIMATE_RE = re.compile(r"ΠΡΟΣΕΓΓΙΣ|ΑΝΑ\s+ΟΜΑΔΑ|ΑΝΑ\s+ΥΠΟΟΜΑΔΑ")

# "—" in the lecturer or room cell. The document prints it where it has
# nothing to say, which is an ANSWER ("δεν καταγράφεται") and not a value.
# Normalised to "" so that `Record.clean_metadata` keeps the KEY -- see
# metadata_schema.ABSENCE_SIGNIFICANT -- and the model is told the field is
# blank instead of borrowing the neighbouring course's lecturer.
_DASH_ONLY_RE = re.compile(r"^[—–\-]+$")

# What a room looks like, for the one case where position cannot say. Rooms in
# this corpus are codes with a digit (ΗΛ2, ΑΠ7, Δ1, ΗΛ3-ΗΛ4), the two bare
# letters ΒΑ and ΕΕΤ, or a named space (ΚΥΠΕΣ ΙΙ, Εργ.Υπολ.Ελέγχου, Αίθουσα
# Η/Υ-Τ&ΤΠ, Αμφ. Βιβλιοθήκης). No lecturer's name is written that way.
_ROOM_LIKE_RE = re.compile(
    r"ΑΙΘΟΥΣΑ|ΑΜΦ|ΚΥΠΕΣ|ΕΡΓ\.|^[Α-Ω]{1,4}\s?[0-9]|^(ΒΑ|ΕΕΤ|Β|Γ)$")

_SESSION_TYPES = (
    ("ΕΡΓΑΣΤΗΡ", "εργαστήριο"),
    ("ΕΡΓ", "εργαστήριο"),
    ("ΦΡΟΝΤΙΣΤΗΡ", "φροντιστήριο"),
    ("ΑΣΚΗΣ", "φροντιστήριο"),
    ("ΘΕΩΡΙΑ", "διάλεξη"),
    ("ΔΙΑΛΕΞ", "διάλεξη"),
)


def _folded(value: str) -> str:
    """Flattened, accent-free, upper-case text for matching."""
    return grids.strip_accents(grids.flatten(value)).upper()


def _blank(value: str) -> bool:
    """True if a cell is empty or only dashes."""
    text = grids.flatten(value)
    return not text or bool(_DASH_ONLY_RE.match(text))


def _session_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    """
    (row index, role -> column) for the Τύπος/Ημέρα/Ώρες header, or None.

    Requires a day column AND an hour column. Either alone appears in other
    tables in this corpus; together, in a table this small, they do not.
    """
    for index, row in enumerate(rows):
        found: dict[str, int] = {}
        for column, cell in enumerate(row):
            folded = _folded(cell)
            if not folded:
                continue
            for role, words in _HEADER_ROLES.items():
                if role not in found and any(w in folded for w in words):
                    found[role] = column
                    break
        if "day" in found and "hours" in found:
            return index, found
    return None


def _distinct(row: list[str]) -> list[str]:
    """
    The values a row actually holds, left to right, without the repeats.

    `grids.table_grid` writes a spanning cell into every coordinate it covers,
    on purpose, so the block header of a three-value row printed across four
    columns arrives as four cells with one value doubled. Reading it as four
    values makes the room the lecturer.
    """
    out: list[str] = []
    for cell in row:
        value = grids.flatten(cell)
        if not value or (out and out[-1] == value):
            continue
        out.append(value)
    return out


def _head_parts(rows: list[list[str]]) -> list[str]:
    """
    The distinct values of the last non-empty row in `rows`, dashes included.

    The "—" the document prints for a lecturer it does not record has to keep
    its COLUMN. Dropped here, "ΘΕΡΜΙΚΕΣ ΕΓΚΑΤΑΣΤΑΣΕΙΣ | — | ΗΛ2" arrived as
    two values and the two-value rule below made ΗΛ2 the lecturer.
    """
    out: list[str] = []
    for row in reversed(rows):
        parts = _distinct(row)
        if not any(not _blank(p) for p in parts):
            continue
        out[:0] = parts
        # Keep reading upwards only while the head is short of its three
        # values. A course header split across two rows by a stray ruling
        # line -- the title on one, the lecturer and room on the next --
        # otherwise arrived as a course named after its lecturer.
        if len(out) >= 3:
            break
    return out


def _block_head(parts: list[str]) -> dict[str, str]:
    """
    Course, lecturers and room from the row above the session header.

    Printed order is title, lecturers, room. Only the FIRST and LAST values
    are given a fixed meaning; anything between them is lecturers, because the
    PDF export splits that cell in two often enough that a fixed count would
    drop half the names.

    A two-value row is read as title + lecturers, not title + room: a course
    with a lecturer and no room is common in this document, and one with a
    room and no lecturer prints "—" in the lecturer cell rather than omitting
    it.
    """
    def value(text: str) -> str:
        """Cell text, or '' if the cell is blank."""
        # Blanked only now that position has been decided; the key survives in
        # the record so `fields_empty` can report it.
        return "" if _blank(text) else text

    if not parts:
        return {}
    if len(parts) == 1:
        return {"course": value(parts[0]), "teachers": "", "room": ""}
    if len(parts) == 2:
        # Two values are normally title + lecturer, and that is the printed
        # order. But a converter that merges the header cells joins the title
        # to the LECTURER and leaves the room standing alone, which made ΗΛ2
        # the lecturer of ΜΙΚΡΟΚΥΜΑΤΑ. Where the second value is written the
        # way a room is written, it is the room.
        second = value(parts[1])
        if _ROOM_LIKE_RE.search(_folded(second)):
            return {"course": value(parts[0]), "teachers": "", "room": second}
        return {"course": value(parts[0]), "teachers": second, "room": ""}
    return {"course": value(parts[0]),
            "teachers": " / ".join(v for v in map(value, parts[1:-1]) if v),
            "room": value(parts[-1])}


def _columns_by_content(rows: list[list[str]]) -> dict[str, int]:
    """
    Session columns identified by what they hold, for a table with no header.

    The PDF export splits a course block at a page boundary, and the half that
    lands on the next page carries the session rows without the header that
    names them. Reusing the previous table's column indices is not safe --
    the two tables need not have the same number of phantom columns -- so the
    columns are found the way `regulation_table` finds its year columns: by
    the only thing that cannot move, the content.
    """
    width = max((len(row) for row in rows), default=0)
    found: dict[str, int] = {}
    for index in range(width):
        column = [row[index] for row in rows if index < len(row)]
        if "day" not in found and any(_days(cell) for cell in column):
            found["day"] = index
            continue
        if "hours" not in found and any(matrix._slot(cell) for cell in column):
            found["hours"] = index
            continue
        if "type" not in found and any(_session_type(cell) for cell in column):
            found["type"] = index
    if "day" not in found or "hours" not in found:
        return {}
    # Whatever is printed to the right of the hours, if anything, is the
    # Σημείωση column. Best effort and only for this repair path: a note put
    # in the wrong metadata key is recoverable, a lost session row is not.
    tail = max((index for index in range(width)
                if any(index < len(row) and row[index].strip() for row in rows)),
               default=-1)
    if tail > found["hours"] and tail not in found.values():
        found["note"] = tail
    return found


def _people(cell: str) -> list[str] | str:
    """
    The lecturer cell as a list of names, or verbatim when it is not one.

    Split on "/" only when every piece is a bare name. The cell also carries
    forms that a split would turn into people who do not exist:

        "Α' Ομάδα: Δενάζης (ΗΛ5) / Β' Ομάδα: Λογοθέτης (ΗΛ6)"
        "Μιχαλακάκου / Κούτμος (εργ.: Νικολαΐδης, Ρωμαίος, Σουφλάς)"

    The first would yield a lecturer called "Α' Ομάδα", which is exactly the
    invented-teacher failure `weekly_timetable` refuses to risk. Anything
    holding a colon or a bracket is kept whole; the reader can still see it
    and no filter can match half of it.
    """
    text = grids.flatten(cell)
    if not text:
        return ""
    if ":" in text or "(" in text:
        return text
    parts = [p.strip() for p in text.split("/") if p.strip()]
    return parts if len(parts) > 1 else text


def _session_type(cell: str) -> list[str]:
    """Canonical session kinds named in the Τύπος cell, e.g. «Θεωρία/Εργ.»."""
    folded = _folded(cell)
    out: list[str] = []
    for piece in re.split(r"[/,·&]| ΚΑΙ ", folded):
        for needle, name in _SESSION_TYPES:
            if needle in piece and name not in out:
                out.append(name)
                break
    return out


def _days(cell: str) -> list[str]:
    """
    The weekdays named in the Ημέρα cell, in printed order.

    A cell reading "Πέμπτη / Παρασκευή" is ONE session split by group, not two
    sessions -- the Σημείωση next to it says "ανά ομάδα". Both days are
    recorded so either retrieves the course, and the span is rendered as the
    document prints it rather than duplicated into two.
    """
    out: list[str] = []
    for piece in re.split(r"[/,]|\bΚΑΙ\b", grids.flatten(cell)):
        day = matrix._weekday_in_cell(piece)
        if day and day not in out:
            out.append(day)
    return out


def _semester_in(caption: str) -> int | None:
    """Semester number named in a caption, or None."""
    m = _SEMESTER_RE.search(_folded(caption))
    return int(m.group(1)) if m else None


def _track_in(caption: str) -> str | None:
    """The caption text if it names a study track (κατεύθυνση), else None."""
    text = grids.flatten(caption)
    return text if _TRACK_RE.search(_folded(text)) else None


def _says_nothing_else(caption: str) -> bool:
    """A caption that carries no semester, period or academic year."""
    return not (_semester_in(caption) or matrix._period(caption)
                or _academic_year(caption))


def _academic_year(caption: str) -> str | None:
    """Academic year in a caption as 'YYYY-YYYY', or None."""
    m = _YEAR_RE.search(grids.flatten(caption))
    return f"{m.group(1)}-{m.group(2)}" if m else None


def _pdf_native_records(path: Path) -> list[Record] | None:
    """
    Parse the per-course PDF from its actual ruled tables.

    Docling is excellent for the DOCX/XLSX variants of this document, but the
    PDF export is pathological for a generic converter: neighbouring course
    tables are sometimes fused, header cells are collapsed, and page breaks
    split a course into a header-only table plus a continuation table.  In the
    2026-27 winter edition that conversion loses nine whole course blocks
    (60 records instead of the 69 blocks present in both the DOCX and XLSX).

    PyMuPDF's table finder reads the ruled PDF geometry directly and preserves
    those small course tables.  This is therefore a PDF-only recovery path;
    DOCX/XLSX continue through the normal Docling route below.  The import is
    deliberately lazy and optional: installations without PyMuPDF simply fall
    back to the existing parser.

    A course may still cross a page boundary.  We keep the same pending-block
    model as `parse`: a header-only table remains open and a continuation table
    on the next page contributes its session rows before the block is flushed.
    """
    try:
        try:
            import fitz  # PyMuPDF's long-standing import name
        except ImportError:  # pragma: no cover - depends on environment
            import pymupdf as fitz  # type: ignore
    except ImportError:
        return None

    try:
        document = fitz.open(str(path))
    except Exception:
        log.exception("%s: PyMuPDF could not open PDF; falling back to Docling",
                      path.name)
        return None

    semester: int | None = None
    track = ""
    period: str | None = None
    year: str | None = None
    semesters_seen: set[int] = set()
    block: dict | None = None
    records: list[Record] = []
    table_count = 0

    # These mirror the caption-state rules in the normal Docling path.  They
    # must survive page boundaries because a continuation table at the top of
    # a page belongs to the course opened on the previous page.
    wrapping = False
    expect_track = False

    def flush() -> None:
        """Finish the course block being collected and emit its Record."""
        nonlocal block
        pending, block = block, None
        if pending is None:
            return
        if not pending["spans"]:
            log.warning("%s: no sessions found for %r (page %s)",
                        path.name, pending["head"].get("course", ""),
                        pending["page"])
            return
        records.append(_record(
            pending["head"], _in_week_order(pending["spans"]),
            path, pending["page"], pending["semester"], pending["track"],
            pending["period"], pending["year"],
        ))

    def apply_caption(caption: str) -> None:
        """Update the current semester, track, period and year from a caption line."""
        nonlocal semester, track, period, year, wrapping, expect_track
        caption = grids.flatten(caption)
        if not caption:
            return

        found = _semester_in(caption)
        if found is not None:
            track = ""
            semester = found
            semesters_seen.add(found)
            wrapping = False
            expect_track = True
            # A combined text block can contain both the semester heading and
            # the period/year masthead, so do not return before collecting it.

        named = _track_in(caption)
        bare_track = _folded(caption).startswith(
            "ΣΥΣΤΗΜΑΤΑ, ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ")
        if named or bare_track:
            track = caption
            wrapping = True
            expect_track = False
        elif found is None and expect_track and _says_nothing_else(caption):
            # Some groups print only "ΣΥΣΤΗΜΑΤΑ, ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ"
            # without the word ΚΑΤΕΥΘΥΝΣΗ.
            track = caption
            wrapping = True
            expect_track = False
        elif found is None and wrapping and _says_nothing_else(caption):
            # Long track headings can be broken into consecutive text blocks.
            track = grids.flatten(f"{track} {caption}")
        elif found is None and track and _says_nothing_else(caption):
            # A new sibling track may likewise omit the keyword entirely.
            track = caption
            wrapping = True

        period = period or matrix._period(caption)
        year = year or _academic_year(caption)

    try:
        for page_number, page in enumerate(document, start=1):
            page_text = page.get_text("text") or ""
            period = period or matrix._period(page_text)
            year = year or _academic_year(page_text)

            # Text between two ruled tables is exactly where this document
            # prints semester/track headings.  Using geometry avoids treating
            # text inside a course table as a caption.
            text_blocks = sorted(
                page.get_text("blocks") or [], key=lambda item: (item[1], item[0]))
            previous_bottom = 0.0

            finder = page.find_tables()
            tables = list(getattr(finder, "tables", []) or [])
            tables.sort(key=lambda table: (table.bbox[1], table.bbox[0]))

            for table in tables:
                table_count += 1
                top = float(table.bbox[1])
                for text_block in text_blocks:
                    y0, y1 = float(text_block[1]), float(text_block[3])
                    if y0 >= previous_bottom - 1.0 and y1 <= top + 1.0:
                        apply_caption(text_block[4])

                raw_rows = table.extract() or []
                rows = [[cell or "" for cell in row] for row in raw_rows]
                if not rows:
                    previous_bottom = float(table.bbox[3])
                    continue

                for parts, columns, data in _segments(rows):
                    if parts and (len(parts) >= 2 or block is None
                                  or block["spans"]):
                        flush()
                        block = {
                            "head": _block_head(parts),
                            "spans": [],
                            "page": page_number,
                            "semester": semester,
                            "track": track,
                            "period": period,
                            "year": year,
                        }
                    elif parts:
                        # A one-cell table at a page break is normally the
                        # wrapped tail of the lecturer cell from the open
                        # course (e.g. ΑΝΑΛΥΣΗ ΣΗΕ in this edition).
                        if block is None:
                            block = {
                                "head": _block_head(parts),
                                "spans": [],
                                "page": page_number,
                                "semester": semester,
                                "track": track,
                                "period": period,
                                "year": year,
                            }
                        else:
                            block["head"]["teachers"] = grids.flatten(
                                f"{block['head'].get('teachers', '')} / {parts[0]}"
                                .strip(" /"))

                    if data and columns:
                        if block is None:
                            log.warning(
                                "%s: PDF session rows on page %s belong to no course",
                                path.name, page_number)
                        else:
                            block["spans"].extend(_spans(data, columns))

                previous_bottom = float(table.bbox[3])

        flush()
    except Exception:
        log.exception("%s: native PDF table recovery failed; falling back to Docling",
                      path.name)
        return None
    finally:
        document.close()

    # A false positive `find_tables()` result should never replace the mature
    # Docling path.  The per-course format has many small tables; requiring at
    # least three usable records is enough to distinguish it from incidental
    # rulings while still supporting short timetable extracts.
    if table_count < 3 or len(records) < 3:
        return None

    if len(records) >= 20 and len(semesters_seen) < 2:
        log.error("%s: native PDF path found %d course(s) but only %d semester "
                  "heading(s); semester metadata is unreliable",
                  path.name, len(records), len(semesters_seen))

    log.info("%s: %d timetable course record(s) via native PDF tables, "
             "semesters=%s", path.name, len(records),
             sorted(semesters_seen) or "-")
    return records


def _pdfplumber_records(path: Path) -> list[Record] | None:
    """
    Secondary PDF recovery path using pdfplumber.

    Some deployments of this project do not install PyMuPDF.  Previously that
    meant the parser silently fell back to Docling, and this particular PDF
    collapsed 69 physical course blocks to 60 logical records.  pdfplumber can
    also read the ruled geometry directly, so use it before accepting the
    lossy Docling fallback.
    """
    try:
        import pdfplumber
    except ImportError:
        return None

    semester: int | None = None
    track = ""
    period: str | None = None
    year: str | None = None
    semesters_seen: set[int] = set()
    block: dict | None = None
    records: list[Record] = []
    table_count = 0
    wrapping = False
    expect_track = False

    def flush() -> None:
        """Finish the course block being collected and emit its Record."""
        nonlocal block
        pending, block = block, None
        if pending is None:
            return
        if not pending["spans"]:
            log.warning("%s: no sessions found for %r (page %s)",
                        path.name, pending["head"].get("course", ""),
                        pending["page"])
            return
        records.append(_record(
            pending["head"], _in_week_order(pending["spans"]),
            path, pending["page"], pending["semester"], pending["track"],
            pending["period"], pending["year"],
        ))

    def apply_caption(caption: str) -> None:
        """Update the current semester, track, period and year from a caption line."""
        nonlocal semester, track, period, year, wrapping, expect_track
        caption = grids.flatten(caption)
        if not caption:
            return
        found = _semester_in(caption)
        if found is not None:
            track = ""
            semester = found
            semesters_seen.add(found)
            wrapping = False
            expect_track = True

        named = _track_in(caption)
        bare_track = _folded(caption).startswith(
            "ΣΥΣΤΗΜΑΤΑ, ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ")
        if named or bare_track:
            track = caption
            wrapping = True
            expect_track = False
        elif found is None and expect_track and _says_nothing_else(caption):
            track = caption
            wrapping = True
            expect_track = False
        elif found is None and wrapping and _says_nothing_else(caption):
            track = grids.flatten(f"{track} {caption}")
        elif found is None and track and _says_nothing_else(caption):
            track = caption
            wrapping = True

        period = period or matrix._period(caption)
        year = year or _academic_year(caption)

    def text_lines_between(page, top: float, bottom: float) -> list[str]:
        """Text lines of a page between two y coordinates, words joined left to right."""
        words = [w for w in (page.extract_words() or [])
                 if float(w.get("top", 0)) >= top - 1.0
                 and float(w.get("bottom", 0)) <= bottom + 1.0]
        words.sort(key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
        lines: list[list[dict]] = []
        for w in words:
            if not lines or abs(float(w["top"]) - float(lines[-1][0]["top"])) > 2.0:
                lines.append([w])
            else:
                lines[-1].append(w)
        return [" ".join(x["text"] for x in line) for line in lines]

    try:
        with pdfplumber.open(str(path)) as document:
            for page_number, page in enumerate(document.pages, start=1):
                page_text = page.extract_text() or ""
                period = period or matrix._period(page_text)
                year = year or _academic_year(page_text)

                tables = list(page.find_tables() or [])
                tables.sort(key=lambda t: (float(t.bbox[1]), float(t.bbox[0])))
                previous_bottom = 0.0

                for table in tables:
                    table_count += 1
                    top = float(table.bbox[1])
                    for line in text_lines_between(page, previous_bottom, top):
                        apply_caption(line)

                    raw_rows = table.extract() or []
                    rows = [[cell or "" for cell in row] for row in raw_rows]
                    if not rows:
                        previous_bottom = float(table.bbox[3])
                        continue

                    for parts, columns, data in _segments(rows):
                        if parts and (len(parts) >= 2 or block is None
                                      or block["spans"]):
                            flush()
                            block = {
                                "head": _block_head(parts),
                                "spans": [],
                                "page": page_number,
                                "semester": semester,
                                "track": track,
                                "period": period,
                                "year": year,
                            }
                        elif parts:
                            if block is None:
                                block = {
                                    "head": _block_head(parts),
                                    "spans": [],
                                    "page": page_number,
                                    "semester": semester,
                                    "track": track,
                                    "period": period,
                                    "year": year,
                                }
                            else:
                                block["head"]["teachers"] = grids.flatten(
                                    f"{block['head'].get('teachers', '')} / {parts[0]}"
                                    .strip(" /"))

                        if data and columns:
                            if block is not None:
                                block["spans"].extend(_spans(data, columns))

                    previous_bottom = float(table.bbox[3])
            flush()
    except Exception:
        log.exception("%s: pdfplumber PDF table recovery failed; falling back to Docling",
                      path.name)
        return None

    if table_count < 3 or len(records) < 3:
        return None
    if len(records) >= 20 and len(semesters_seen) < 2:
        log.error("%s: pdfplumber path found %d course(s) but only %d semester heading(s)",
                  path.name, len(records), len(semesters_seen))
    log.info("%s: %d timetable course record(s) via pdfplumber tables, semesters=%s",
             path.name, len(records), sorted(semesters_seen) or "-")
    return records


# ---------------------------------------------------------------------------

def score(probe) -> float:
    """See registry.py for what a scorer may look at and why."""
    if probe.document is None:
        return 0.0

    value = 0.0

    # The masthead names the reorganisation. Worth less than the shape,
    # because a retitled edition must still route here.
    if probe.has_any("ΑΝΑ ΜΑΘΗΜΑ", "ΑΝΑ ΜΑΘΗΜΑΤΑ"):
        value += 0.45
    elif probe.has_any("ΩΡΟΛΟΓΙΟ ΠΡΟΓΡΑΜΜΑ"):
        value += 0.1

    # The shape, and the decisive test: several small tables each carrying a
    # Ημέρα + Ώρες header. Nothing else in this corpus is laid out that way.
    blocks = 0
    matrices = 0
    for table in probe.tables[:12]:
        rows = grids.table_grid(table)
        if not rows:
            continue
        if _session_header(rows) is not None:
            blocks += 1
        if matrix._weekday_header(rows) is not None:
            matrices += 1

    if blocks >= 3:
        value += 0.5
    elif blocks:
        value += 0.3

    # A day/hour matrix belongs to `weekly_timetable` whatever its masthead
    # says. This document contains "Πρόγραμμα Εαρινού Εξαμήνου" too, so the
    # two scorers see some of the same vocabulary and only the shape separates
    # them cleanly.
    if matrices:
        value -= 0.5

    return value


def parse(path: str | Path) -> Iterator[Record]:
    """
    One record per course block, assembled across tables where necessary.

    A block is normally one table: the course header, the session header and
    the session rows. In the PDF export it is not. A block that crosses a page
    boundary is split into two tables, and four of the 58 courses in this
    edition are:

        page 4, last table   Ηλεκτρονικά Ισχύος ΙΙ | Καμπίτσης | ΗΛ2
                             Τύπος | Ημέρα | Ώρες | Σημείωση
        page 5, first table  Θεωρία | Παρασκευή | 9:00–14:00
                             Εργαστήριο | Τετάρτη / Παρασκευή | 15:00–20:00

    Parsed one table at a time, the first half has no hours and is dropped and
    the second half has no course and is either dropped or, where the wrapped
    lecturer cell also spilled over, emitted as a course called
    "Κουλουρίδης". So the loop keeps a pending block and flushes it when the
    next course header arrives, rather than at the end of each table.
    """
    path = Path(path)

    # The PDF export can lose whole course blocks when converted to Docling
    # tables.  Read its ruled tables directly when PyMuPDF is available; the
    # DOCX/XLSX paths remain unchanged.
    if path.suffix.lower() == ".pdf":
        native = _pdf_native_records(path)
        if native is None:
            # Do not immediately accept the lossy Docling PDF conversion.
            # In the 2026-27 per-course export it collapses 69 course blocks
            # to 60. pdfplumber is a second geometry-aware recovery backend.
            native = _pdfplumber_records(path)
        if native is not None:
            yield from native
            return

    document = loader.load(path)
    above = grids.captions_for_tables(document)

    semester: int | None = None
    track: str = ""
    period: str | None = None
    year: str | None = None
    semesters_seen: set[int] = set()
    seen = 0
    block: dict | None = None

    def flush() -> Iterator[Record]:
        """Finish the course block being collected and yield its Record."""
        nonlocal block
        pending, block = block, None
        if pending is None:
            return
        if not pending["spans"]:
            # A course header whose hours never arrived. Worth a line: it is
            # the shape a lost continuation takes, and no record count shows
            # it because the record simply never exists.
            log.warning("%s: no sessions found for %r (page %s)",
                        path.name, pending["head"]["course"], pending["page"])
            return
        yield _record(pending["head"], _in_week_order(pending["spans"]),
                      path, pending["page"],
                      pending["semester"], pending["track"], period, year)

    for table in getattr(document, "tables", []) or []:
        # Captions are read for EVERY table, including ones this parser does
        # not recognise, because the headings that carry the semester are
        # attached to whichever table follows them.
        wrapping = False
        expect_track = False
        for caption in reversed(above.get(getattr(table, "self_ref", None), [])):
            found = _semester_in(caption)
            if found is not None:
                # A semester heading ends the κατεύθυνση groups under the old
                # one, even when the number is unchanged: this document
                # reprints "ΕΞΑΜΗΝΟ 7ο" above each track in turn. Cleared
                # rather than kept, so a group that declares no track is
                # labelled with none instead of with its neighbour's.
                track = ""
                semester = found
                semesters_seen.add(found)
                wrapping = False
                expect_track = True
                continue
            named = _track_in(caption)
            if named or (expect_track and _says_nothing_else(caption)):
                # The line under a semester heading is the track whether or
                # not it says so: the 9th-semester robotics page heads its
                # group "ΣΥΣΤΗΜΑΤΑ, ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ" with no keyword at
                # all.
                track = grids.flatten(caption)
                wrapping = True
                expect_track = False
                continue
            if wrapping and _says_nothing_else(caption):
                # The PDF export breaks a long κατεύθυνση heading into two
                # text items, and the second holds no keyword of its own, so
                # the track arrived as "... Λογισμικό & Υλικό / Κατεύθυνση"
                # with the half that names the second κατεύθυνση missing.
                # Safe here because the only text between two tables in this
                # document is the heading itself.
                track = grids.flatten(f"{track} {caption}")
                continue
            if track and _says_nothing_else(caption):
                # A heading standing between two course tables while a track
                # is already in force is the NEXT track, keyword or not: the
                # groups are siblings. Requiring a track to be set first is
                # what keeps the document's opening note -- which also names
                # no semester -- from becoming the first course's track.
                track = grids.flatten(caption)
                wrapping = True
                continue
            period = period or matrix._period(caption)
            year = year or _academic_year(caption)

        rows = grids.table_grid(table)
        if not rows:
            continue
        page = grids.table_page(table)

        for parts, columns, data in _segments(rows):
            # TWO values or more is a course header. ONE value, arriving while
            # a block is still waiting for its hours, is the tail of a
            # lecturer cell that wrapped across the page break: promoting it
            # produced a course called "Κουλουρίδης" whose hours belonged to
            # the five-lecturer course above it. One value anywhere else is a
            # course that prints no lecturer and no room, of which this
            # edition has two.
            if parts and (len(parts) >= 2 or block is None or block["spans"]):
                for record in flush():
                    seen += 1
                    yield record
                block = {"head": _block_head(parts), "spans": [], "page": page,
                         "semester": semester, "track": track}
            elif parts:
                block["head"]["teachers"] = grids.flatten(
                    f"{block['head'].get('teachers', '')} / {parts[0]}"
                    .strip(" /"))

            if not data or not columns:
                continue
            if block is None:
                log.warning("%s: session rows on page %s belong to no course",
                            path.name, page)
                continue
            block["spans"].extend(_spans(data, columns))

    for record in flush():
        seen += 1
        yield record

    if seen >= 20 and len(semesters_seen) < 2:
        # The forward-carry described in the module docstring has nothing to
        # carry. Every course in the document has just been labelled with one
        # semester or with none, and no record count catches that.
        log.error("%s: %d course(s) but only %d semester heading(s) found; "
                  "semester metadata is unreliable for this ingest",
                  path.name, seen, len(semesters_seen))

    log.info("%s: %d timetable course record(s), semesters=%s",
             path.name, seen, sorted(semesters_seen) or "-")


def _column_names_only(row: list[str]) -> bool:
    """A row holding nothing but words from the session header."""
    filled = [c for c in row if c.strip()]
    return bool(filled) and all(
        any(word in _folded(cell) for words in _HEADER_ROLES.values()
            for word in words)
        for cell in filled)


def _is_session(row: list[str], columns: dict[str, int]) -> bool:
    """Whether this row names a weekday or an hour range in its own columns."""
    def cell(role: str) -> str:
        """Text of the cell in the column with ``role``; '' if there is no such column."""
        index = columns.get(role)
        return (grids.flatten(row[index])
                if index is not None and index < len(row) else "")
    return bool(_days(cell("day"))) or matrix._slot(cell("hours")) is not None


def _segments(rows: list[list[str]]) -> list[tuple[list[str], dict, list]]:
    """
    (head values, columns, session rows) for every course block in one table.

    Normally one block per table. Not always: a conversion that merges two
    adjacent course tables -- which is what the PDF export of this document
    does -- puts the second course's header row in the middle of the first
    course's session rows. Taking only the FIRST Ημέρα/Ώρες header therefore
    read the whole merged table as one course and lost the other entirely.
    So the table is split at EVERY session header, and the rows between one
    block's last session and the next header are that next block's head.
    """
    headers = []
    for index, row in enumerate(rows):
        found = _session_header([row])
        if found is not None:
            headers.append((index, found[1]))

    if not headers:
        # No header of its own: either the second half of a block split across
        # a page, or a course header whose header row stayed behind. Content
        # decides which.
        columns = _columns_by_content(rows)
        if columns:
            return [([], columns, rows)]
        return [(_head_parts(rows[:1]) if len(rows) <= 2 else [], {}, [])]

    out = []
    head_rows = rows[:headers[0][0]]
    for position, (index, columns) in enumerate(headers):
        end = headers[position + 1][0] if position + 1 < len(headers) else len(rows)
        data = rows[index + 1:end]
        following: list[list[str]] = []
        while position + 1 < len(headers) and data \
                and not _is_session(data[-1], columns):
            following.insert(0, data.pop())
        out.extend(_split_on_heads(_head_parts(head_rows), columns, data))
        head_rows = following
    return out


def _split_on_heads(head: list[str], columns: dict[str, int],
                    data: list[list[str]]) -> list[tuple[list[str], dict, list]]:
    """
    Split a run of session rows wherever a new course header appears in it.

    Splitting on the Τύπος/Ημέρα/Ώρες header alone is not enough, because
    there is no guarantee the merged table still HAS that header where the
    second course begins: a converter that joins two course tables may drop
    the repeated header, or split it across two bands so that the row reads
    "Ημέρα | Σημείωση" and no longer names an hours column.

    What does survive is the course header itself: a row naming no weekday
    and no hour range, sitting among rows that do. That is the boundary.

    ANY number of values counts, including one. Requiring two was the reason
    nine courses were still being swallowed: this converter merges the header
    cells, so the row arrives as the single value "ΣΥΓΧΡΟΝΗ ΦΥΣΙΚΗ ΚΟΥΝΑΒΗΣ"
    rather than as title, lecturer and room. A one-value header is also how
    the document prints a course with no lecturer and no room recorded.

    What separates a header from a wrapped title -- which looks identical --
    is position, not shape: a session has to have been seen first. Before the
    first session of a block, an odd row is the tail of that block's own
    header, and `parse` reattaches it there.
    """
    out, chunk, seen = [], [], False
    for row in data:
        if _is_session(row, columns):
            chunk.append(row)
            seen = True
            continue
        if _column_names_only(row):
            chunk.append(row)
            continue
        parts = [p for p in _distinct(row) if not _blank(p)]
        if parts and seen:
            # The head can be spread over more than one row -- the title on
            # one, the lecturer and room on the next. Anything non-session
            # sitting at the end of the chunk belongs to the new head, not to
            # the course above; without this the second course was named
            # after its lecturer.
            above: list[list[str]] = []
            while chunk and not _is_session(chunk[-1], columns) \
                    and not _column_names_only(chunk[-1]):
                above.insert(0, chunk.pop())
            out.append((head, columns, chunk))
            head = [p for r in above + [row] for p in _distinct(r)
                    if not _blank(p)]
            chunk, seen = [], False
            continue
        chunk.append(row)
    out.append((head, columns, chunk))
    return out


def _spans(rows: list[list[str]], columns: dict[str, int]) -> list[dict]:
    """One entry per session row, in the order the table prints them."""
    out: list[dict] = []

    def cell(row: list[str], role: str) -> str:
        """Text of the cell in the column with ``role``; '' if there is no such column."""
        index = columns.get(role)
        return grids.flatten(row[index]) if index is not None and index < len(row) else ""

    for row in rows:
        if not any(c.strip() for c in row):
            continue
        # The header repeated where the table broke across pages.
        if _session_header([row]) is not None:
            continue
        # The same header where only PART of it survived the conversion. In
        # the PDF export the four column names land in two bands, so the row
        # the parser sees reads "Ημέρα | Σημείωση" -- no hours column, so the
        # test above does not recognise it, and it was emitted as a session.
        if _column_names_only(row):
            continue

        hours = cell(row, "hours")
        days = _days(cell(row, "day"))
        types = _session_type(cell(row, "type"))
        note = cell(row, "note")
        slot = matrix._slot(hours)
        if not days and slot is None:
            # A row that names neither a weekday nor an hour range is not a
            # session. It is what a course header from the NEXT course looks
            # like when the conversion merges two course tables into one --
            # which is what the PDF export does, and what put a span reading
            # "ΛΟΓΙΣΜΟΣ ΣΥΝΑΡΤΗΣΕΩΝ ΜΙΑΣ ΜΕΤΑΒΛΗΤΗΣ ΚΑΛΑΝΤΩΝΗΣ ΒΑ" inside
            # ΣΥΓΧΡΟΝΗ ΦΥΣΙΚΗ. Testing the raw cell for text is not enough;
            # it has to PARSE as a day or an hour range.
            continue
        out.append({
            "days": days,
            "printed_day": cell(row, "day"),
            "start": slot[0] if slot else "",
            "end": slot[1] if slot else "",
            "printed_hours": hours,
            "types": types,
            "note": note,
            "approximate": bool(_APPROXIMATE_RE.search(_folded(note))),
        })

    return out


def _in_week_order(spans: list[dict]) -> list[dict]:
    """
    Sorted for reading, once the block is complete.

    Done here rather than in `_spans` because a block split across a page
    boundary is two calls to `_spans`, and concatenating two sorted lists
    leaves Monday after Friday.
    """
    return sorted(spans, key=lambda s: (
        matrix._DAY_ORDER.get(s["days"][0], 99) if s["days"] else 99,
        s["start"]))


def _hours(span: dict) -> int:
    """
    Weekly hours for one span.

    A span printed over two days is a lab split by group -- the same hours,
    attended once -- so it counts once. Counting both would tell a student
    their week is longer than it is.
    """
    if not (span["start"] and span["end"]):
        return 0
    return max(0, int(span["end"][:2]) - int(span["start"][:2]))


def _record(head: dict, spans: list[dict], path: Path, page: int | None,
            semester: int | None, track: str, period: str | None,
            year: str | None) -> Record:
    """
    Build the timetable Record of one course: its weekly sessions (day, time,
    room, type) plus semester, track, period and academic year.
    """
    course = head["course"]
    approximate = any(span["approximate"] for span in spans)

    days: list[str] = []
    for span in spans:
        for day in span["days"]:
            if day not in days:
                days.append(day)

    metadata: dict = {
        "kind": "timetable_course",
        "course": course,
        "course_title": course,
        "teachers": _people(head.get("teachers", "")),
        # Emitted even when blank; see _DASH_ONLY_RE.
        "room": head.get("room", ""),
        "day": days,
        "time": [f"{s['start']}-{s['end']}" for s in spans if s["start"]],
        "session_type": sorted({t for s in spans for t in s["types"]}),
        "sessions": len(spans),
        "source_document": path.name,
    }
    if semester is not None:
        metadata["semester"] = semester
    if track:
        metadata["track"] = track
    if period:
        metadata["period"] = period
    if year:
        metadata["academic_year"] = year
    if not approximate:
        # Only when every span is stated precisely. A course whose lab is
        # printed as "Πέμπτη / Παρασκευή 15:00–21:00, ανά ομάδα" occupies six
        # hours of a window a student attends once, and no arithmetic on this
        # document can say how many of them are theirs. A total of 14 for
        # Ηλεκτρικές Μηχανές would be a number the department never published.
        metadata["weekly_hours"] = sum(_hours(span) for span in spans)
    if approximate:
        # Read by nothing yet, and that is fine: it exists so a caller CAN
        # prefer the official timetable for these hours, and so the reason a
        # record disagrees with it is visible in the metadata block.
        metadata["schedule_precision"] = "κατά προσέγγιση"

    return Record(kind="timetable_course", text=_render(course, spans, metadata),
                  metadata=metadata, page=page)


def _render(course: str, spans: list[dict], metadata: dict) -> str:
    """
    The sentence a student would read. Prose for the same reason
    `exam_schedule._render` gives: a sentence embeds near the question that
    asks for it and a pipe-separated row does not.
    """
    bits = [f"{course}."]
    if metadata.get("semester"):
        bits.append(f"Εξάμηνο: {metadata['semester']}ο.")
    if metadata.get("track"):
        bits.append(f"{metadata['track']}.")

    people = metadata.get("teachers")
    if people:
        bits.append("Διδάσκοντες: "
                    + (", ".join(people) if isinstance(people, list) else people)
                    + ".")
    if metadata.get("room"):
        bits.append(f"Αίθουσα: {metadata['room']}.")

    lines = []
    for span in spans:
        day = " / ".join(matrix._DAY_LABEL.get(d, d.title())
                         for d in span["days"]) or span["printed_day"]
        when = (f"{span['start']}-{span['end']}" if span["start"]
                else span["printed_hours"])
        detail = list(span["types"])
        if span["note"]:
            detail.append(span["note"])
        suffix = f" ({', '.join(detail)})" if detail else ""
        lines.append(f"{day} {when}{suffix}".strip())
    bits.append("Ωρολόγιο πρόγραμμα: " + "· ".join(lines) + ".")

    if metadata.get("weekly_hours"):
        bits.append(f"Σύνολο ωρών εβδομαδιαίως: {metadata['weekly_hours']}.")

    if metadata.get("schedule_precision"):
        # Only on the records it applies to. The document's own preamble says
        # the group-by-group split of these hours is approximate, and a
        # student reading this passage needs that before they turn up.
        bits.append("Προσοχή: οι ώρες αυτές σημειώνονται ως κατά προσέγγιση ή "
                    "ανά ομάδα· επιβεβαιώστε με το επίσημο ωρολόγιο πρόγραμμα "
                    "ή τη γραμματεία.")
    return " ".join(bits)