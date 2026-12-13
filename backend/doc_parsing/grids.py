"""
Turning a docling table into rows a parser can read.

EVERYTHING HERE IS HEADER-DRIVEN, NOT POSITIONAL
------------------------------------------------
This is the design decision that answers "the documents may change shape".
No parser in this package says "the date is column 0". They say "the date is
the column whose header maps to the `date` role", and the mapping lives in
`funcs.table_fields._ALIASES`, which already knows that this department prints
ΗΜΕΡ/ΝΙΑ on one page and ΗΜΕΡΟΜΗΝΙΑ on the next.

The consequences are worth stating, because they are the whole point:

  * columns reordered      -> nothing breaks, nothing to change
  * a column added         -> it is carried through as extra metadata under
                              its own printed header
  * a column removed       -> that role is absent; the record still parses
  * a header RENAMED       -> add one line to table_fields._ALIASES
  * the table stops being  -> the parser's score drops, registry routes to a
    a table at all            different parser or to the generic chunker, and
                              ingestion._health logs the collapse in counts

THE THREE SHAPES THIS CORPUS ACTUALLY PRODUCES
----------------------------------------------
1. Merged leading cell. One date, several exams underneath it. docling emits
   the date once and leaves the following rows blank -- `forward_fill`.

2. Stacked sub-rows. One grid row whose cells each hold N newline-separated
   values, one per exam:

       28/8/2026 | ΠΑΡΑΣΚΕΥΗ | 12-15   | ΗΛ5 | ΑΣΥΡΜΑΤΗ ΔΙΑΔΟΣΗ       | ΚΩΤΣΟΠΟΥΛΟΣ
                              15-18     ΗΛ5   ΗΛΕΚΤΡΙΚΕΣ ΕΓΚΑΤΑΣΤΑΣΕΙΣ  ΠΑΠΑΓΕΩΡΓΙΟΥ

   Read naively that is one exam in two rooms at two times taught by two
   people, which is exactly the kind of confidently wrong answer this system
   exists to avoid. `split_stacked` expands it into two records.

3. Wrapped text. A long course title broken across lines inside one cell, with
   every other cell holding one line. Indistinguishable from shape 2 by line
   count alone, which is why `split_stacked` requires the line counts to AGREE
   across at least two cells before it splits anything. When in doubt it joins,
   because a joined record is readable and a wrongly split one invents data.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Iterator, Sequence

log = logging.getLogger(__name__)

_WS = re.compile(r"[ \t\u00a0]+")


def strip_accents(text: str) -> str:
    """Remove diacritics from a string (None becomes '')."""
    return "".join(
        c for c in unicodedata.normalize("NFD", str(text or ""))
        if unicodedata.category(c) != "Mn"
    )


def norm_header(name: str) -> str:
    """ΗΜΕΡ/ΝΙΑ, Ημερ/νία and ΗΜΕΡΝΙΑ all collapse to the same key."""
    return re.sub(r"[^\w]", "", strip_accents(name).upper())


def clean_cell(value: Any) -> str:
    """Collapse runs of spaces, keep newlines -- split_stacked needs them."""
    text = str(value if value is not None else "")
    lines = [_WS.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def flatten(value: Any) -> str:
    """One line, for when the newlines have already been used."""
    return " ".join(str(value or "").split())


# ---------------------------------------------------------------------------
# docling -> grid
# ---------------------------------------------------------------------------

def _cell_span(cell, start_name: str, end_name: str,
               span_name: str) -> tuple[int, int]:
    """Half-open Docling cell span, compatible across schema versions."""
    start = int(getattr(cell, start_name, 0) or 0)
    end = getattr(cell, end_name, None)
    if end is None:
        end = start + int(getattr(cell, span_name, 1) or 1)
    return start, max(start + 1, int(end))


def _merge_cell_text(left: str, right: str) -> str:
    """Keep distinct overlapping cell text without destroying line breaks."""
    left, right = clean_cell(left), clean_cell(right)
    if not left:
        return right
    if not right or right == left or right in left:
        return left
    if left in right:
        return right
    return f"{left}\n{right}"


def _grid_from_table_cells(data) -> list[list[str]]:
    """
    Reconstruct the grid used by modern Docling releases.

    Current Docling serialises TableData as `table_cells` plus half-open row
    and column offsets. Older cached documents exposed `data.grid` directly.
    Repeating a spanning cell into every covered coordinate intentionally
    preserves the behaviour parsers already expect from the legacy grid.
    """
    cells = list(getattr(data, "table_cells", []) or [])
    if not cells:
        return []

    row_spans = [
        _cell_span(cell, "start_row_offset_idx", "end_row_offset_idx",
                   "row_span")
        for cell in cells
    ]
    col_spans = [
        _cell_span(cell, "start_col_offset_idx", "end_col_offset_idx",
                   "col_span")
        for cell in cells
    ]

    nrows = int(getattr(data, "num_rows", 0) or 0)
    ncols = int(getattr(data, "num_cols", 0) or 0)
    nrows = max([nrows, *(end for _start, end in row_spans)], default=0)
    ncols = max([ncols, *(end for _start, end in col_spans)], default=0)
    if nrows <= 0 or ncols <= 0:
        return []

    rows = [["" for _ in range(ncols)] for _ in range(nrows)]
    for index, cell in enumerate(cells):
        text = clean_cell(getattr(cell, "text", "") or "")
        row_start, row_end = row_spans[index]
        col_start, col_end = col_spans[index]
        for row in range(row_start, min(row_end, nrows)):
            for column in range(col_start, min(col_end, ncols)):
                rows[row][column] = _merge_cell_text(
                    rows[row][column], text)

    return rows


def table_grid(table) -> list[list[str]]:
    """
    A docling TableItem as a rectangular list of cleaned strings.

    Reads legacy `table.data.grid` when available, otherwise reconstructs the
    same shape from modern `table.data.table_cells`. `export_to_dataframe()`
    is not used: it
    promotes the first row to column labels, and several tables in this corpus
    have a banner row above the header ("ΕΞΑΜΗΝΟ 7ο", "ΟΜΑΔΑ Α") that would be
    consumed as headers and lost. Those banners carry the semester and the
    group, which is metadata nothing downstream can recover.
    """
    data = getattr(table, "data", None)
    grid = getattr(data, "grid", None)
    if grid:
        rows = [
            [clean_cell(getattr(cell, "text", cell)) for cell in row]
            for row in grid
        ]
    else:
        rows = _grid_from_table_cells(data)
    if not rows:
        return []

    width = max((len(r) for r in rows), default=0)
    return [r + [""] * (width - len(r)) for r in rows]


def table_page(table) -> int | None:
    """Page number a docling table starts on, or None."""
    prov = getattr(table, "prov", None) or []
    if not prov:
        return None
    return getattr(prov[0], "page_no", None)


# ---------------------------------------------------------------------------
# shape repair
# ---------------------------------------------------------------------------

def forward_fill(rows: list[list[str]], columns: Sequence[int] | None = None,
                 stop=None) -> list[list[str]]:
    """
    Carry a value down into the blank cells beneath it.

    Only for columns that were merged in the original -- passing every column
    would propagate a course title onto the next course. Callers name the
    columns they know to be merged (date, weekday), which they can do because
    they resolved those columns by header.
    """
    if not rows:
        return rows
    width = len(rows[0])
    targets = list(columns) if columns is not None else []
    out = [list(r) for r in rows]
    last: dict[int, str] = {}
    for row in out:
        # `stop` marks a row that must not inherit anything -- an exam with no
        # date, whose blank weekday would otherwise be filled from the last
        # dated row above it and read as fact.
        if stop is not None and any(stop(c) for c in row):
            last.clear()
            continue
        for i in targets:
            if i >= width:
                continue
            if row[i].strip():
                last[i] = row[i]
            elif i in last:
                row[i] = last[i]
    return out


def split_stacked(row: Sequence[str]) -> list[list[str]]:
    """
    Expand one grid row into the sub-rows its cells actually hold.

    Splits only when at least two cells agree on a line count greater than
    one, and every multi-line cell has either that count or exactly one line.
    A single multi-line cell among single-line neighbours is wrapped text and
    is joined instead.
    """
    counts: dict[int, int] = {}
    for cell in row:
        n = len([l for l in cell.split("\n") if l.strip()])
        if n > 1:
            counts[n] = counts.get(n, 0) + 1

    if not counts:
        return [[flatten(c) for c in row]]

    height, agreeing = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    if agreeing < 2:
        return [[flatten(c) for c in row]]

    for cell in row:
        n = len([l for l in cell.split("\n") if l.strip()])
        if n not in (0, 1, height):
            # Ragged. Splitting would pair the wrong values together, so don't.
            log.debug("ragged stacked row (%s vs %d); joining instead",
                      [len(c.split(chr(10))) for c in row], height)
            return [[flatten(c) for c in row]]

    out: list[list[str]] = []
    for index in range(height):
        piece: list[str] = []
        for cell in row:
            lines = [l for l in cell.split("\n") if l.strip()]
            if len(lines) == height:
                piece.append(flatten(lines[index]))
            else:
                piece.append(flatten(" ".join(lines)))
        out.append(piece)
    return out


# ---------------------------------------------------------------------------
# header resolution
# ---------------------------------------------------------------------------

def _aliases() -> dict[str, str]:
    """Header alias table from ``table_fields`` (imported lazily to avoid a cycle)."""
    from funcs.table_fields import _ALIASES
    return _ALIASES


def header_row(rows: list[list[str]], min_roles: int = 2) -> int | None:
    """
    The index of the row that names the columns, or None.

    Found by role count rather than by position: a table may open with one or
    more banner rows, and in this corpus it usually does. The first row in
    which `min_roles` cells map to a known role wins.
    """
    aliases = _aliases()
    for index, row in enumerate(rows):
        hits = sum(1 for cell in row if norm_header(flatten(cell)) in aliases)
        if hits >= min_roles:
            return index
    return None


def role_columns(header: Sequence[str]) -> dict[str, int]:
    """role name -> column index, first occurrence wins."""
    aliases = _aliases()
    out: dict[str, int] = {}
    for index, cell in enumerate(header):
        role = aliases.get(norm_header(flatten(cell)))
        if role and role not in out:
            out[role] = index
    return out


def captions_above(rows: list[list[str]], header_index: int) -> list[str]:
    """
    The banner rows printed above the header.

    These carry semester, κατεύθυνση and ομάδα, and `table_fields.
    canonical_fields` takes them as its `captions` argument -- it treats them
    as the only trusted source for those three, precisely because the
    chunker's heading stack persists across unrelated content.
    """
    out: list[str] = []
    for row in rows[:header_index]:
        text = flatten(" ".join(c for c in row if c.strip()))
        if text:
            out.append(text)
    return out


# A banner, a masthead, or the two merged. Above this it is body prose, and
# handing a page of it to canonical_fields means finding a semester number in
# a sentence that is not about the semester.
MAX_CAPTION_CHARS = 320


def captions_for_tables(document, limit: int = 16) -> dict[str, list[str]]:
    """
    table -> the short text lines printed above it, nearest first.

    `captions_above` only sees rows INSIDE the table grid, and in this corpus
    the banner that names the semester is printed above the table, not in it.
    So every exam record came out with no `semester` at all -- and `semester`
    is what QueryHints infers, what apply_semester_filter filters on and what
    the ECE_UPATRAS facet boost lifts. "Εξετάσεις 7ου εξαμήνου" could not work.

    Selected by DOCUMENT ORDER, not by coordinates: docling's reading-order
    model already puts the banner before its table, and comparing bounding
    boxes would mean knowing which coordinate origin this docling version
    reports, which changes between them.

    Long lines are dropped, but the ceiling is generous. It was 120
    characters, on the assumption that a banner reads "ΕΞΑΜΗΝΟ 7ο". Docling
    frequently merges the whole page masthead into one text item --

        ΠΟΛΥΤΕΧΝΙΚΗ ΣΧΟΛΗ ΠΡΟΓΡΑΜΜΑ ΧΕΙΜΕΡΙΝΟΥ ΕΞΑΜΗΝΟΥ ΤΜΗΜΑ ΗΛΕΚΤΡΟΛΟΓΩΝ
        ΜΗΧΑΝΙΚΩΝ ΑΚΑΔΗΜΑΪΚΟΥ ΕΤΟΥΣ 2025-2026 ΚΑΙ ΤΕΧΝΟΛΟΓΙΑΣ ΥΠΟΛΟΓΙΣΤΩΝ
        ΕΞΑΜΗΝΟ 5Ο

    -- which is 150 characters and was therefore thrown away, taking the only
    statement of the semester with it. Ten of twelve timetable tables came out
    with `semester` unset.

    `table_fields.semester_in` already reads that merged form correctly, so
    the ceiling only needs to be above a masthead and below a paragraph.
    """
    out: dict[str, list[str]] = {}
    recent: list[str] = []
    try:
        items = document.iterate_items()
    except Exception:
        return out

    for item, _level in items:
        ref = getattr(item, "self_ref", None)
        if getattr(item, "data", None) is not None and hasattr(item, "prov"):
            # A table. Snapshot what came before it, nearest first.
            if ref:
                out[ref] = list(reversed(recent))
            recent = []
            continue
        text = flatten(getattr(item, "text", "") or "")
        if text and len(text) <= MAX_CAPTION_CHARS:
            recent.append(text)
            if len(recent) > limit:
                recent.pop(0)
    return out


def rows_as_dicts(rows: list[list[str]], header_index: int,
                  lookup: dict | None = None
                  ) -> Iterator[tuple[dict[str, str], list[str], int]]:
    """
    Yield (printed-header -> value, raw sub-row, source grid row) per sub-row.

    The printed header is kept as the key, not the canonical role, so that a
    column this package has no role for still reaches the index as metadata
    under the name the document gave it. `table_fields.canonical_fields` adds
    the stable keys alongside.

    `lookup` is a `line_repair` line map for this table's page. When it is
    present, sub-rows are found from the line GEOMETRY inside each cell; when
    it is not, `split_stacked` falls back to reading newlines.

    That fallback is now the degraded path rather than the main one. Docling
    space-joins the lines inside a cell, so on real docling output there are
    no newlines to read and `split_stacked` splits nothing -- which is how a
    three-exam row reached the index as one record claiming three courses.
    See the docstring of `line_repair`.
    """
    header = [flatten(c) for c in rows[header_index]]
    for group, raw in enumerate(rows[header_index + 1:]):
        if not any(c.strip() for c in raw):
            continue
        if lookup:
            from doc_parsing.line_repair import expand_row
            pieces = expand_row(raw, lookup)
        else:
            pieces = split_stacked(raw)
        for piece in pieces:
            fields = {}
            for index, value in enumerate(piece):
                name = header[index] if index < len(header) else f"col{index}"
                if not name:
                    name = f"col{index}"
                if value.strip():
                    fields[name] = value.strip()
            if fields:
                # `group` is the index of the ORIGINAL grid row. Sub-rows of
                # one row share it, which is what lets exam_schedule hand the
                # first sitting label to the first sub-row and the second to
                # the second.
                yield fields, piece, group
