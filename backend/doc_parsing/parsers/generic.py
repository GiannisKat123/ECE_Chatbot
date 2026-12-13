"""
Docling-backed fallback for documents without a specialised parser.

The fallback preserves document structure without pretending to understand a
domain-specific schema. Prose is grouped under headings. Tables receive extra
care: Docling cell spans are reconstructed, continuation fragments are joined,
and one Record is emitted per logical data row instead of per whole table.

Final size/overlap chunking remains the responsibility of funcs.ingestion.
If Docling or this parser fails, ingestion.generic_chunks is still the final
safety net.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date as dt_date, datetime, time as dt_time
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, loader
from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "generic_docling"
EXPECTED: dict[str, tuple[int, int]] = {}

_HEADING_LABELS = {"section_header", "title"}
_TEXT_LABELS = {
    "text",
    "paragraph",
    "list_item",
    "caption",
    "footnote",
    "code",
    "formula",
}
_TABLE_LABELS = {"table", "document_index"}

# Used only to split a stacked key cell such as
# "2020-2021 2019-2020 ..." into independent logical rows. Restricting this
# rule to the first two columns prevents years inside legal prose from being
# mistaken for row keys.
_ACADEMIC_YEAR = re.compile(
    r"\b(?:19|20)\d{2}\s*[-\u2013\u2014]\s*(?:19|20)\d{2}\b"
)

# PDF generators frequently draw a border twice: once for the fill rectangle
# and once for the visible stroke.  pdfplumber then reports two boundaries a
# few points apart and turns this four-column table into eight columns.  Edges
# inside this distance are one logical border.
_PDF_EDGE_TOLERANCE = 8.0


@dataclass
class _TableMatrix:
    """
    A table as a rectangular grid of cell texts.

    Attributes:
        headers:    Column headers.
        rows:       Body rows, one list of cell texts per row.
        origins:    For each cell, the index of the source row it came from
                    (cells spanning several rows share one origin), or None.
        page_start / page_end: Pages the table covers.
    """
    headers: list[str]
    rows: list[list[str]]
    origins: list[list[int | None]]
    page_start: int | None
    page_end: int | None
    explicit_header: bool

    @property
    def ncols(self) -> int:
        """Number of columns: the widest of the header and the rows."""
        return max(
            [len(self.headers), *(len(row) for row in self.rows)],
            default=0,
        )


def score(_probe) -> float:
    """Never compete with specialised parsers; registry selects us directly."""
    return 0.0


def _clean(value) -> str:
    """Cell or text value as one clean line ('' for None)."""
    return grids.flatten(value or "")


def _label(item) -> str:
    """Lower-case docling label of an item (e.g. 'section_header', 'table')."""
    value = getattr(item, "label", "") or ""
    return str(getattr(value, "value", value)).lower()


def _page_of(item) -> int | None:
    """Page number an item starts on, from its provenance; None if unknown."""
    provenance = getattr(item, "prov", None) or []
    return getattr(provenance[0], "page_no", None) if provenance else None


def _text_of(item) -> str:
    """Clean text of a docling item."""
    return _clean(getattr(item, "text", "") or "")


def _section_title(stack: list[str], fallback: str) -> str:
    """
    Section label from the last three open headings, or ``fallback`` when none is open.
    """
    return " > ".join(stack[-3:]) if stack else fallback


def _join_distinct(left: str, right: str) -> str:
    """
    Join two texts, skipping the second when it is empty or already contained in the first.
    """
    left, right = _clean(left), _clean(right)
    if not left:
        return right
    if not right or right == left or right in left:
        return left
    if left in right:
        return right
    return f"{left} {right}"


def _span(cell, start: str, end: str, fallback_span: str) -> tuple[int, int]:
    """Start and end index of a cell along one axis (rows or columns), at least one wide."""
    first = int(getattr(cell, start, 0) or 0)
    last = getattr(cell, end, None)
    if last is None:
        last = first + int(getattr(cell, fallback_span, 1) or 1)
    return first, max(first + 1, int(last))


def _matrix_from_cells(table) -> _TableMatrix | None:
    """Reconstruct a rectangular grid while retaining merged-cell identity."""
    data = getattr(table, "data", None)
    cells = list(getattr(data, "table_cells", []) or [])
    if not cells:
        return None

    row_spans = [_span(cell, "start_row_offset_idx", "end_row_offset_idx", "row_span")
                 for cell in cells]
    col_spans = [_span(cell, "start_col_offset_idx", "end_col_offset_idx", "col_span")
                 for cell in cells]
    nrows = int(getattr(data, "num_rows", 0) or 0)
    ncols = int(getattr(data, "num_cols", 0) or 0)
    nrows = max([nrows, *(end for _start, end in row_spans)], default=0)
    ncols = max([ncols, *(end for _start, end in col_spans)], default=0)
    if not nrows or not ncols:
        return None

    values = [["" for _ in range(ncols)] for _ in range(nrows)]
    origins: list[list[int | None]] = [
        [None for _ in range(ncols)] for _ in range(nrows)
    ]

    header_cells = [
        (index, cell) for index, cell in enumerate(cells)
        if bool(getattr(cell, "column_header", False))
    ]
    header_end = max(
        (row_spans[index][1] for index, _cell in header_cells),
        default=0,
    )

    for index, cell in enumerate(cells):
        text = _clean(getattr(cell, "text", "") or "")
        row_start, row_end = row_spans[index]
        col_start, col_end = col_spans[index]
        for row in range(row_start, min(row_end, nrows)):
            for column in range(col_start, min(col_end, ncols)):
                values[row][column] = _join_distinct(values[row][column], text)
                origins[row][column] = index

    # Some backends do not set column_header. A multi-column table with more
    # than one row still needs a usable header, so use its first row. A 1x1
    # page continuation must not be promoted to a header.
    explicit_header = bool(header_cells)
    if header_end == 0 and ncols > 1 and nrows > 1:
        header_end = 1

    headers: list[str] = []
    for column in range(ncols):
        parts: list[str] = []
        for row in range(header_end):
            value = values[row][column]
            if value and value not in parts:
                parts.append(value)
        headers.append(" / ".join(parts))

    body = [row[:] for row in values[header_end:]]
    body_origins = [row[:] for row in origins[header_end:]]
    keep = [index for index, row in enumerate(body) if any(_clean(v) for v in row)]

    page = _page_of(table)
    return _TableMatrix(
        headers=headers,
        rows=[body[index] for index in keep],
        origins=[body_origins[index] for index in keep],
        page_start=page,
        page_end=page,
        explicit_header=explicit_header,
    )


def _matrix_from_grid(table) -> _TableMatrix:
    """Compatibility path for cached Docling objects without table_cells."""
    raw = grids.table_grid(table)
    rows = [[_clean(cell) for cell in row] for row in raw if any(_clean(c) for c in row)]
    ncols = max((len(row) for row in rows), default=0)
    rows = [row + [""] * (ncols - len(row)) for row in rows]
    header_end = 1 if len(rows) > 1 and ncols > 1 else 0
    headers = rows[0] if header_end else ["" for _ in range(ncols)]
    body = rows[header_end:]
    origins = [
        [row_index * max(1, ncols) + column for column in range(ncols)]
        for row_index in range(len(body))
    ]
    page = _page_of(table)
    return _TableMatrix(
        headers=headers,
        rows=body,
        origins=origins,
        page_start=page,
        page_end=page,
        explicit_header=False,
    )


def _table_matrix(table) -> _TableMatrix:
    """
    Build the grid of a docling table from its cells, falling back to its exported grid.
    """
    return _matrix_from_cells(table) or _matrix_from_grid(table)


def _box_area(box) -> float:
    """Area of an (x0, y0, x1, y1) box (0 for inverted boxes)."""
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _contains_box(outer, inner, tolerance: float = 0.75) -> bool:
    """True if ``outer`` contains ``inner``, allowing a small tolerance."""
    return (
        outer[0] - tolerance <= inner[0]
        and outer[1] - tolerance <= inner[1]
        and outer[2] + tolerance >= inner[2]
        and outer[3] + tolerance >= inner[3]
    )


def _cluster_edges(values: list[float]) -> list[float]:
    """Merge coordinate values closer than the PDF edge tolerance into one edge each."""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= _PDF_EDGE_TOLERANCE:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


def _pdf_text(page, box) -> str:
    """Text inside a geometric cell, inset to avoid adjacent-border bleed."""
    x0, top, x1, bottom = box
    inset = (x0 + 0.7, top + 0.2, x1 - 0.7, bottom - 0.2)
    try:
        return _clean(page.crop(inset, strict=False).extract_text() or "")
    except Exception:
        return ""


def _merge_wrapped_key_rows(
    rows: list[list[str]],
    origins: list[list[int | None]],
) -> tuple[list[list[str]], list[list[int | None]]]:
    """Rejoin a wrapped non-year key such as 'Όλα τα προηγούμενα ακαδ. έτη'."""
    out_rows: list[list[str]] = []
    out_origins: list[list[int | None]] = []
    for row, row_origins in zip(rows, origins):
        first = row[0] if row else ""
        previous = out_rows[-1] if out_rows else None
        if (previous
                and not _ACADEMIC_YEAR.search(first)
                and not _ACADEMIC_YEAR.search(previous[0])
                and row[1:] == previous[1:]):
            previous[0] = _join_distinct(previous[0], first)
            continue
        out_rows.append(row[:])
        out_origins.append(row_origins[:])
    return out_rows, out_origins


def _matrix_from_pdf_table(page, table, page_no: int) -> _TableMatrix | None:
    """
    Reconstruct a ruled PDF table from one geometric coordinate system.

    Docling split vertically merged cells at unrelated row boundaries in the
    duration table.  The legal basis became three fragments and the fourth row
    lost it entirely.  pdfplumber exposes the actual spanning rectangles, so a
    cell is assigned to every logical key row its rectangle covers.
    """
    boxes = list(dict.fromkeys(getattr(table, "cells", []) or []))
    if not boxes:
        return None

    x_edges = _cluster_edges([edge for box in boxes for edge in (box[0], box[2])])
    if len(x_edges) < 2:
        return None

    mapped: list[dict] = []
    for source_index, box in enumerate(boxes):
        col_start = min(range(len(x_edges)), key=lambda i: abs(x_edges[i] - box[0]))
        col_end = min(range(len(x_edges)), key=lambda i: abs(x_edges[i] - box[2]))
        if col_end <= col_start:
            continue
        mapped.append({
            "source": source_index,
            "box": box,
            "col_start": col_start,
            "col_end": col_end,
            "text": _pdf_text(page, box),
        })

    # Remove text-line rectangles nested inside a proper table cell with the
    # same logical column span.  Keeping both makes the selected value depend
    # on which line happens to cross a row's midpoint.
    cells: list[dict] = []
    for cell in mapped:
        nested = any(
            other is not cell
            and cell["col_start"] == other["col_start"]
            and cell["col_end"] == other["col_end"]
            and _contains_box(other["box"], cell["box"])
            and _box_area(other["box"]) > _box_area(cell["box"]) * 1.05
            for other in mapped
        )
        if not nested:
            cells.append(cell)
    if not cells:
        return None

    ncols = len(x_edges) - 1
    single_column = {
        column: [cell for cell in cells
                 if cell["col_start"] == column
                 and cell["col_end"] == column + 1]
        for column in range(ncols)
    }
    candidates = {column: found for column, found in single_column.items() if found}
    if not candidates:
        return None

    # The most segmented physical column supplies logical row bands.  In a
    # record table this is normally the key column; vertically merged context
    # columns intentionally contain fewer cells.
    anchor_column = max(candidates, key=lambda c: (len(candidates[c]), -c))
    bands = sorted(candidates[anchor_column], key=lambda cell: cell["box"][1])
    if not bands:
        return None

    values: list[list[str]] = []
    value_origins: list[list[int | None]] = []
    for row_index, band in enumerate(bands):
        top, bottom = band["box"][1], band["box"][3]
        middle = (top + bottom) / 2
        row: list[str] = []
        origins: list[int | None] = []
        for column in range(ncols):
            covering = [
                cell for cell in cells
                if cell["col_start"] <= column < cell["col_end"]
                and cell["box"][1] - 0.75 <= middle <= cell["box"][3] + 0.75
            ]

            # The first band is the header.  A multi-column source rectangle
            # is a true colspan and its full text belongs to every covered
            # logical column.  Otherwise crop the whole header band so a
            # multiline heading is not reduced to its middle printed line.
            if row_index == 0:
                spanning = [cell for cell in covering
                            if cell["col_end"] - cell["col_start"] > 1]
                if spanning:
                    chosen = max(spanning, key=lambda cell: _box_area(cell["box"]))
                    row.append(chosen["text"])
                    origins.append(chosen["source"])
                else:
                    header_box = (x_edges[column], top,
                                  x_edges[column + 1], bottom)
                    row.append(_pdf_text(page, header_box))
                    origins.append(None)
                continue

            if not covering:
                row.append("")
                origins.append(None)
                continue
            # Prefer the most column-specific cell; among equals prefer the
            # tallest because it is the vertically merged source context.
            chosen = min(
                covering,
                key=lambda cell: (
                    cell["col_end"] - cell["col_start"],
                    -(cell["box"][3] - cell["box"][1]),
                    -len(cell["text"]),
                ),
            )
            row.append(chosen["text"])
            origins.append(chosen["source"])
        values.append(row)
        value_origins.append(origins)

    explicit_header = len(values) > 1 and ncols > 1
    if explicit_header:
        headers = values[0]
        body, body_origins = _merge_wrapped_key_rows(
            values[1:], value_origins[1:])
    else:
        headers = ["" for _ in range(ncols)]
        body, body_origins = values, value_origins

    return _TableMatrix(
        headers=headers,
        rows=body,
        origins=body_origins,
        page_start=page_no,
        page_end=page_no,
        explicit_header=explicit_header,
    )


def _pdf_table_matrices(path: Path) -> dict[int, list[_TableMatrix]]:
    """Page-numbered native matrices; empty when PDF geometry is unavailable."""
    if path.suffix.lower() != ".pdf":
        return {}
    try:
        import pdfplumber
    except ImportError:
        return {}

    out: dict[int, list[_TableMatrix]] = {}
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page_no, page in enumerate(pdf.pages, start=1):
                tables = list(page.find_tables() or [])
                # PowerPoint/Word exports sometimes expose small text tables
                # wholly inside the real ruled table.  They are detector
                # artifacts, not independent logical tables.
                tables = [
                    table for table in tables
                    if not any(
                        other is not table
                        and _contains_box(other.bbox, table.bbox)
                        and _box_area(other.bbox) > _box_area(table.bbox) * 1.2
                        for other in tables
                    )
                ]
                matrices = [
                    matrix for table in tables
                    if (matrix := _matrix_from_pdf_table(page, table, page_no))
                    is not None
                ]
                if matrices:
                    out[page_no] = matrices
    except Exception:
        log.warning("Could not reconstruct native PDF tables from %s",
                    path.name, exc_info=True)
        return {}
    return out


def _continuation_text(matrix: _TableMatrix) -> str:
    """
    All distinct cell texts of a table, used when a table continues on the next page without a header.
    """
    values: list[str] = []
    for row in matrix.rows:
        for value in row:
            value = _clean(value)
            if value and value not in values:
                values.append(value)
    return " ".join(values)


def _is_continuation(
    matrix: _TableMatrix,
    previous: _TableMatrix,
) -> bool:
    """
    A narrow continuation test for a table split across adjacent pages.

    The old rule treated every headerless table without an academic-year key
    as a continuation. That was specific to the duration-regulation PDF and
    swallowed weekly timetable matrices, whose first columns contain time
    slots rather than years. A continuation must now be shape-compatible and
    page-adjacent to the table before it.
    """
    if matrix.explicit_header or not matrix.rows or not previous.rows:
        return False

    if (matrix.page_start is not None and previous.page_end is not None
            and matrix.page_start not in (previous.page_end,
                                          previous.page_end + 1)):
        return False

    # The known page-overflow shape: one prose cell continuing the final wide
    # cell of a multi-column table.
    if matrix.ncols == 1 and previous.ncols > 1 and len(matrix.rows) <= 3:
        return True

    # A renderer may preserve the original width and leave every column except
    # the final prose column blank. This is also a continuation. A populated
    # time/day matrix is not.
    if matrix.ncols == previous.ncols:
        return all(
            not any(_clean(value) for value in row[:-1])
            and bool(_clean(row[-1]))
            for row in matrix.rows
        )
    return False


def _append_continuation(
    matrix: _TableMatrix,
    text: str,
    page_end: int | None,
) -> None:
    """
    Append a continued table's text to the last row (or rows sharing its last cell) of the previous table.
    """
    if not text or not matrix.rows:
        return
    last_column = matrix.ncols - 1
    final_origin = matrix.origins[-1][last_column]
    targets = [len(matrix.rows) - 1]
    final_value = _clean(matrix.rows[-1][last_column])
    if final_origin is not None:
        targets = [
            index for index, origins in enumerate(matrix.origins)
            if origins[last_column] == final_origin
        ]
    # Some converters duplicate a vertically merged cell instead of retaining
    # one shared origin.  Equal terminal values are the same printed cell and
    # must all receive a continuation on the next page.
    if final_value:
        targets = sorted(set(targets) | {
            index for index, row in enumerate(matrix.rows)
            if _clean(row[last_column]) == final_value
        })
    for index in targets:
        matrix.rows[index][last_column] = _join_distinct(
            matrix.rows[index][last_column],
            text,
        )
    if page_end is not None:
        matrix.page_end = max(matrix.page_end or page_end, page_end)


def _expand_stacked_row(
    row: list[str],
    origins: list[int | None],
) -> list[tuple[list[str], list[int | None]]]:
    """Split stacked academic-year keys while carrying merged context down."""
    candidate_column = None
    matches: list[str] = []
    for column, value in enumerate(row[:2]):
        found = [_clean(match) for match in _ACADEMIC_YEAR.findall(value)]
        if len(found) > len(matches):
            candidate_column, matches = column, found

    if candidate_column is None or len(matches) < 2:
        return [(row, origins)]

    out: list[tuple[list[str], list[int | None]]] = []
    for match in matches:
        expanded = row[:]
        expanded[candidate_column] = match
        out.append((expanded, origins[:]))
    return out


def _logical_fields(headers: list[str], row: list[str]) -> list[tuple[str, str]]:
    """Preserve physical columns even when one printed header spans several."""
    fields: list[tuple[str, str]] = []
    totals: dict[str, int] = {}
    for header in headers:
        key = _clean(header).casefold()
        if key:
            totals[key] = totals.get(key, 0) + 1
    for column, value in enumerate(row):
        value = _clean(value)
        if not value:
            continue
        header = _clean(headers[column] if column < len(headers) else "")
        header = header or f"Column {column + 1}"
        key = header.casefold()
        if totals.get(key, 0) > 1:
            header = f"{header} [column {column + 1}]"
        fields.append((header, value))
    return fields


# What identifies a row, in rough order of how strongly it identifies one.
# Academic years are first because the regulation tables are keyed on them, but
# a general table is keyed on a date, a code or a number, and a parser that
# only knew about academic years labelled every other table's rows with a
# truncated sentence.
_KEY_TOKEN = re.compile(
    r"\b(?:19|20)\d{2}\s*[-\u2013\u2014]\s*(?:19|20)\d{2}\b"   # 2025-2026
    r"|\b\d{4}-\d{2}-\d{2}\b"                                    # 2026-04-23
    r"|\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b"                         # 23/4/2026
    r"|\b[A-ZΑ-Ω][A-ZΑ-Ω0-9_.\-]{2,15}\d\b"                       # ECE_Y505
    r"|\b(?:19|20)\d{2}\b"                                        # 2026
)


def _row_key(fields: list[tuple[str, str]]) -> str:
    """
    A short label for the row, taken from its leading fields.

    Used for metadata only, so a miss costs a less useful label rather than a
    lost row.
    """
    for _header, value in fields[:2]:
        match = _KEY_TOKEN.search(value)
        if match:
            return _clean(match.group(0))
    for _header, value in fields[:2]:
        if len(value) <= 60:
            return value
    return fields[0][1][:160] if fields else ""


# ---------------------------------------------------------------------------
# Native handling for formats Docling reads badly or not at all
# ---------------------------------------------------------------------------
#
# Two gaps, both silent:
#
# * .json is not a Docling format at all. loader.load raises, build_chunks
#   catches it and falls through to the general chunker, and a scraped
#   directory is split by size -- one person's contact hours landing in the
#   middle of another person's biography.
# * .xlsx is a Docling format, but a workbook arrives as an unlabelled
#   sequence of tables. Which sheet a row came from is exactly the context a
#   timetable row needs ("3ο εξάμηνο"), and it is not recoverable afterwards.
#
# Both are read here instead, and emit the same Records as everything else, so
# nothing downstream changes.

# How a boolean is written into a passage. Words, because the answer model
# reads these as text; change the pair for a corpus in another language.
_BOOL_WORDS = ("ναι", "όχι")

_EXCEL_SUFFIXES = {".xlsx", ".xlsm", ".xltx"}
_JSON_SUFFIXES = {".json", ".jsonl", ".ndjson"}

# A header cell is short. A row of real values is not, which is what keeps the
# first data row of a headerless sheet from being promoted to a header.
_HEADER_MAX_CHARS = 40
# How far into a sheet to look for the header before giving up. Spreadsheets
# open with a title, a blank row, sometimes a note.
_HEADER_SEARCH_ROWS = 8


def _excel_cell(value) -> str:
    """
    One cell as text.

    openpyxl returns datetimes, and floats that are really integers. Left
    alone a semester of 2 becomes '2.0' and stops matching any filter, and a
    date becomes '2026-04-23 00:00:00'.
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.hour or value.minute or value.second:
            return value.isoformat(sep=" ", timespec="minutes")
        return value.date().isoformat()
    if isinstance(value, dt_date):
        return value.isoformat()
    if isinstance(value, dt_time):
        return value.strftime("%H:%M")
    if isinstance(value, bool):
        # Before the numeric branches: bool is a subclass of int. And NOT via
        # _clean, which is grids.flatten -- `str(value or "")` turns False into
        # an empty string, so a 'Paid: False' cell disappeared from the row
        # entirely and the record silently claimed nothing about it. Zero was
        # lost the same way.
        return _BOOL_WORDS[0] if value else _BOOL_WORDS[1]
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    return _clean(value)


def _excel_header_at(rows: list[list[str]]) -> int | None:
    """
    Index of the row naming the columns, or None if the sheet is not a grid.

    FIX: this required the header row to fill 60% of the sheet's width. A
    timetable merges 'ΔΕΥΤΕΡΑ' across four columns, so openpyxl reports the day
    once and four blanks -- a header row filling six cells of twenty. Every
    such sheet failed the test, fell into the not-a-grid branch, and became ONE
    record for the whole sheet: four sheets, four chunks, each an unsearchable
    wall of text.

    A header is now recognised by what it is rather than how much of the row it
    covers: at least two short cells, no cell long enough to be prose, and real
    rows underneath it.
    """
    if not rows:
        return None
    for index, row in enumerate(rows[:_HEADER_SEARCH_ROWS]):
        filled = [cell for cell in row if cell.strip()]
        # One filled cell is a title, not a header.
        if len(filled) < 2:
            continue
        if any(len(cell) > _HEADER_MAX_CHARS for cell in filled):
            continue
        # Something has to be underneath, or this row IS the data.
        following = rows[index + 1:]
        if any(sum(1 for c in r if c.strip()) >= 2 for r in following):
            return index
    return None


def _excel_span_headers(header: list[str]) -> list[str]:
    """
    Carry a merged header rightwards over the columns it spans.

    'ΔΕΥΤΕΡΑ' merged across the course and room columns is stored once, so the
    room column had no name and its rows came out as 'Column 3'. Inheriting the
    span means the room is at least labelled with its day; _logical_fields then
    numbers the repeats so the two do not collapse into one field.
    """
    out = list(header)
    for index in range(1, len(out)):
        if not out[index].strip():
            out[index] = out[index - 1]
    return out


def _excel_fill_merges(rows: list[list[str]]) -> list[list[str]]:
    """
    Carry a value down into the blanks beneath it.

    A merged cell is returned by openpyxl as its value in the top-left and
    None everywhere else, with no marker on the blanks. In a spreadsheet that
    is how 'same semester as the row above' is written, so a blank under a
    value inherits it.

    LEADING blanks only. Filling every blank invented data on a timetable: an
    empty 10-11 slot under an 11-12 class is 'no class', not 'the same class
    again', and the reader was scheduling lectures that do not happen. A merged
    key sits at the START of a row -- semester, sheet, date -- so filling stops
    at the first cell that has a value of its own.
    """
    out: list[list[str]] = []
    for row in rows:
        row = list(row)
        if out:
            for column in range(len(row)):
                if row[column].strip():
                    break
                if column < len(out[-1]):
                    row[column] = out[-1][column]
        out.append(row)
    return out


def _excel_matrices(path: Path) -> Iterator[tuple[str, _TableMatrix]]:
    """One (sheet name, matrix) per visible, tabular sheet."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        log.warning("openpyxl is not installed; %s falls back to Docling",
                    path.name)
        return

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            # A hidden sheet is working scratch -- a lookup list, a pivot
            # cache. It answers nothing and its columns are not fields.
            if getattr(sheet, "sheet_state", "visible") != "visible":
                continue

            rows = [[_excel_cell(cell) for cell in row]
                    for row in sheet.iter_rows(values_only=True)]
            rows = [row for row in rows if any(cell.strip() for cell in row)]
            if not rows:
                continue

            width = max(len(row) for row in rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            keep = [c for c in range(width) if any(row[c].strip() for row in rows)]
            rows = [[row[c] for c in keep] for row in rows]
            if not rows:
                continue

            at = _excel_header_at(rows)
            if at is None or len(rows) - at < 2:
                # Not a grid: a notes sheet, a single value, a pivot. Yielding
                # a header here would put a VALUE in the column-name position
                # and every row would inherit it as a field name.
                yield sheet.title, _TableMatrix(
                    headers=[], rows=rows, origins=[[None] * len(rows[0])
                                                    for _ in rows],
                    page_start=None, page_end=None, explicit_header=False,
                )
                continue

            body = _excel_fill_merges(rows[at + 1:])
            yield sheet.title, _TableMatrix(
                headers=_excel_span_headers(rows[at]),
                rows=body,
                origins=[[None] * len(rows[at]) for _ in body],
                page_start=None,
                page_end=None,
                explicit_header=True,
            )
    finally:
        workbook.close()


def describe(path: str | Path) -> list[dict]:
    """
    What this parser decides about a file, without producing records.

    A diagnostic, not part of the pipeline. When a workbook yields far fewer
    records than it has rows, the question is always the same -- which sheets
    were recognised as grids, where each header was found, and how many body
    rows survived -- and answering it by reading logs means reproducing the
    ingest. Call it directly:

        from doc_parsing.generic_docling import describe
        for row in describe("programma.xlsx"):
            print(row)
    """
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix in _EXCEL_SUFFIXES:
        out = []
        for name, matrix in _excel_matrices(path):
            out.append({
                "sheet": name,
                "grid": matrix.explicit_header,
                "headers": matrix.headers[:8],
                "rows": len(matrix.rows),
                "columns": matrix.ncols,
            })
        return out

    if suffix in _JSON_SUFFIXES:
        objects = _json_objects(path)
        return [{
            "objects": len(objects),
            "collections": sorted({o.get("_collection") for o in objects
                                   if o.get("_collection")}),
            "first_fields": [key for key, _v in _json_fields(dict(objects[0]))][:10]
            if objects else [],
        }]

    return [{"format": suffix, "handled_by": "docling"}]


def _excel_records(path: Path, document_title: str) -> Iterator[Record]:
    """
    One record per spreadsheet row, tagged with the sheet it came from.

    The sheet name becomes the section, which is what puts '3ο εξάμηνο' in
    front of a row whose own cells never mention a semester.
    """
    emitted = 0
    for index, (sheet_name, matrix) in enumerate(_excel_matrices(path), start=1):
        if not matrix.explicit_header:
            text = "\n".join(" ".join(c for c in row if c) for row in matrix.rows)
            if not text.strip():
                continue
            emitted += 1
            yield Record(
                kind="generic_section",
                text=f"{sheet_name}\n{text}",
                metadata={
                    "kind": "generic_section",
                    "content_type": "section",
                    "title": sheet_name,
                    "section": sheet_name,
                    "sheet": sheet_name,
                    "source_file": path.name,
                },
            )
            continue

        for record in _table_row_records(
            matrix,
            path=path,
            stack=[sheet_name],
            document_title=document_title,
            table_index=index,
            extra={"sheet": sheet_name},
        ):
            emitted += 1
            yield record

    log.info("%s: %d spreadsheet record(s)", path.name, emitted)


# --- JSON ------------------------------------------------------------------
#
# Depth six, not three: a nested timetable is list -> entry -> 'slots' -> slot
# -> field, which is already five levels. Cut shorter, the day and hour of
# every class disappear and the rendered value says only 'kind: Διάλεξη'.
_JSON_MAX_DEPTH = 6
_JSON_MAX_VALUE_CHARS = 400
_JSON_DROP = {"id", "uuid", "_id", "raw", "html"}
_JSON_TITLE_KEYS = ("page_title", "title", "name", "fullname", "course",
                    "heading", "subject")


def _json_value(value, depth: int = 0) -> str:
    """
    Any JSON value as readable text.

    A nested list of objects rendered with str() puts a Python repr in the
    chunk -- "{'kind': 'Διάλεξη', 'slots': [{'day': 'Δευτέρα', ...}]}" -- which
    matches a question about "Δευτέρα 9-11" only by accident. Rendered as
    'key: value' pairs, the words a student types are present as words.
    """
    if value is None or depth > _JSON_MAX_DEPTH:
        return ""
    if isinstance(value, bool):
        # Words, not True/False: the answer model reads these as text. Change
        # the pair for a corpus in another language.
        return _BOOL_WORDS[0] if value else _BOOL_WORDS[1]
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            if key in _JSON_DROP:
                continue
            # 'day_en' beside 'day': the same fact in a language this corpus
            # does not answer in, at twice the length.
            if key.endswith("_en") and key[:-3] in value:
                continue
            text = _json_value(item, depth + 1)
            if text:
                parts.append(f"{key}: {text}")
        return ", ".join(parts)
    if isinstance(value, (list, tuple)):
        parts = [t for t in (_json_value(v, depth + 1) for v in value) if t]
        if not parts:
            return ""
        nested = any(isinstance(v, (dict, list, tuple)) for v in value)
        return ("; " if nested else ", ").join(parts)
    return _clean(value)


def _json_fields(record: dict) -> list[tuple[str, str]]:
    """
    (key, value) pairs of a JSON record to show as text, dropping internal keys and flattening nested values.
    """
    fields: list[tuple[str, str]] = []
    for key, value in record.items():
        if key in _JSON_DROP:
            continue
        if isinstance(value, dict) and not any(
            isinstance(v, (dict, list, tuple)) for v in value.values()
        ):
            # A flat sub-object is one layer of bookkeeping around fields that
            # belong to the record. A structured one is a value in its own
            # right and keeps its name.
            fields.extend(_json_fields(value))
            continue
        text = _json_value(value)
        if not text:
            continue
        if len(text) > _JSON_MAX_VALUE_CHARS:
            text = text[:_JSON_MAX_VALUE_CHARS].rsplit(" ", 1)[0] + "…"
        fields.append((str(key), text))
    return fields


def _json_objects(path: Path) -> list[dict]:
    """Every object in the file, whatever container it arrived in."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")

    if path.suffix.lower() in (".jsonl", ".ndjson"):
        out = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                out.append(parsed)
        return out

    data = json.loads(raw)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        return []

    # {"courses": [...], "staff": [...]}: take the objects from EVERY list and
    # tag each with the key it came from. Using only a single list meant a file
    # with two collections collapsed into one record holding both, and taking
    # the first would have silently dropped the second.
    out: list[dict] = []
    for key, value in data.items():
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    out.append({"_collection": key, **item})
    if out:
        return out
    # No lists at all: a single object document, e.g. a config or one record.
    return [data]


def _json_records(path: Path, document_title: str) -> Iterator[Record]:
    """One record per JSON object, fields labelled and flattened."""
    objects = _json_objects(path)
    emitted = 0

    for index, obj in enumerate(objects, start=1):
        # Which top-level list this object came from. Metadata, not a field:
        # printing '_collection: staff' in the passage body would read as one
        # more fact about the person.
        collection = obj.pop("_collection", None) if isinstance(obj, dict) else None
        fields = _json_fields(obj)
        if not fields:
            continue
        lookup = {key.casefold(): value for key, value in fields}
        title = next((lookup[k] for k in _JSON_TITLE_KEYS if lookup.get(k)), "")
        if not title:
            # A record with no identifying field still needs a name: an empty
            # section reaches the prompt as a passage about nothing.
            title = next((value for _key, value in fields if len(value) <= 80),
                         document_title)

        emitted += 1
        yield Record(
            kind="generic_table_row",
            text="\n".join([title, *(f"{key}: {value}" for key, value in fields)]),
            metadata={
                "kind": "generic_table_row",
                "content_type": "json_record",
                "title": title,
                "section": title,
                "source_file": path.name,
                "row_index": index,
                "table_headers": [key for key, _value in fields],
                "table_columns": len(fields),
                **({"collection": collection} if collection else {}),
            },
        )

    log.info("%s: %d JSON record(s)", path.name, emitted)


def _table_row_records(
    matrix: _TableMatrix,
    *,
    path: Path,
    stack: list[str],
    document_title: str,
    table_index: int,
    extra: dict | None = None,
) -> Iterator[Record]:
    """
    One Record per logical data row.

    `extra` is merged into every row's metadata. The spreadsheet reader uses it
    to stamp the sheet name onto each row: which sheet a row came from is the
    context a timetable row needs ('3ο εξάμηνο') and it cannot be recovered
    once the rows are separated from the workbook.
    """
    section = _section_title(stack, document_title)
    logical_index = 0

    for row, origins in zip(matrix.rows, matrix.origins):
        for expanded, _expanded_origins in _expand_stacked_row(row, origins):
            fields = _logical_fields(matrix.headers, expanded)
            if not fields:
                continue
            logical_index += 1
            key = _row_key(fields)
            lines = [section, "Table row:"] if section else ["Table row:"]
            lines.extend(f"{header}: {value}" for header, value in fields)

            metadata = {
                "kind": "generic_table_row",
                "content_type": "table_row",
                "title": stack[-1] if stack else document_title,
                "section": section,
                "source_file": path.name,
                "table_index": table_index,
                "row_index": logical_index,
                "row_key": key,
                "table_headers": [header for header, _value in fields],
                "table_columns": len(fields),
            }
            if matrix.page_start is not None:
                metadata["page_start"] = matrix.page_start
            if matrix.page_end is not None:
                metadata["page_end"] = matrix.page_end
            if extra:
                metadata.update(extra)

            yield Record(
                kind="generic_table_row",
                text="\n".join(line for line in lines if line),
                metadata=metadata,
                page=matrix.page_start,
            )


def _table_records(
    tables: list,
    *,
    path: Path,
    stack: list[str],
    document_title: str,
    native_pdf: dict[int, list[_TableMatrix]] | None = None,
    native_used: dict[int, int] | None = None,
) -> Iterator[Record]:
    """Join page continuations and emit row-level records."""
    logical_tables: list[_TableMatrix] = []
    for table in tables:
        page = _page_of(table)
        matrix = None
        if native_pdf and native_used is not None and page is not None:
            position = native_used.get(page, 0)
            candidates = native_pdf.get(page, [])
            if position < len(candidates):
                matrix = candidates[position]
                native_used[page] = position + 1
        matrix = matrix or _table_matrix(table)
        if logical_tables and _is_continuation(matrix, logical_tables[-1]):
            _append_continuation(
                logical_tables[-1],
                _continuation_text(matrix),
                matrix.page_end,
            )
            continue
        logical_tables.append(matrix)

    for table_index, matrix in enumerate(logical_tables, start=1):
        yield from _table_row_records(
            matrix,
            path=path,
            stack=stack,
            document_title=document_title,
            table_index=table_index,
        )


def _section_record(
    *,
    path: Path,
    stack: list[str],
    document_title: str,
    body: list[str],
    first_page: int | None,
    last_page: int | None,
) -> Record | None:
    """
    One Record for a document section (its heading path and body text); None if the body is empty.
    """
    text = "\n".join(part for part in body if part).strip()
    if not text:
        return None

    section = _section_title(stack, document_title)
    metadata = {
        "kind": "generic_section",
        "content_type": "section",
        "title": stack[-1] if stack else document_title,
        "section": section,
        "source_file": path.name,
    }
    if first_page is not None:
        metadata["page_start"] = first_page
    if last_page is not None:
        metadata["page_end"] = last_page

    rendered = f"{section}\n{text}" if section else text
    return Record(
        kind="generic_section",
        text=rendered,
        metadata=metadata,
        page=first_page,
    )


def parse(path: str | Path) -> Iterator[Record]:
    """Yield structural fallback records from a Docling-supported document."""
    path = Path(path)

    # Read these two here rather than through Docling.
    #
    # .json is not a Docling format at all: loader.load raises, build_chunks
    # catches it, and the document falls through to the size-based chunker --
    # so a scraped directory is split by character budget and one person's
    # contact hours land in the middle of another person's biography.
    #
    # .xlsx IS a Docling format, but a workbook arrives as an unlabelled run of
    # tables. Which sheet a row came from is exactly the context that row needs,
    # and it is not recoverable once the rows are separated from the workbook.
    suffix = path.suffix.lower()
    if suffix in _EXCEL_SUFFIXES:
        yield from _excel_records(path, _clean(path.stem))
        return
    if suffix in _JSON_SUFFIXES:
        yield from _json_records(path, _clean(path.stem))
        return

    document = loader.load(path)
    document_title = _clean(getattr(document, "name", "") or path.stem)

    stack: list[str] = []
    body: list[str] = []
    first_page: int | None = None
    last_page: int | None = None
    pending_tables: list = []
    pending_stack: list[str] = []
    emitted = 0
    native_pdf = _pdf_table_matrices(path)
    native_used: dict[int, int] = {}

    def flush_section() -> Record | None:
        """Emit the section collected so far as a Record and start a new one."""
        nonlocal body, first_page, last_page
        record = _section_record(
            path=path,
            stack=stack,
            document_title=document_title,
            body=body,
            first_page=first_page,
            last_page=last_page,
        )
        body = []
        first_page = None
        last_page = None
        return record

    def flush_tables() -> list[Record]:
        """Emit the tables collected so far as Records under their section."""
        nonlocal pending_tables, pending_stack
        records = list(_table_records(
            pending_tables,
            path=path,
            stack=pending_stack,
            document_title=document_title,
            native_pdf=native_pdf,
            native_used=native_used,
        )) if pending_tables else []
        pending_tables = []
        pending_stack = []
        return records

    for item, level in document.iterate_items():
        label = _label(item)
        page = _page_of(item)

        if label in _TABLE_LABELS:
            record = flush_section()
            if record is not None:
                emitted += 1
                yield record
            if not pending_tables:
                pending_stack = stack[:]
            pending_tables.append(item)
            continue

        for record in flush_tables():
            emitted += 1
            yield record

        if label in _HEADING_LABELS:
            record = flush_section()
            if record is not None:
                emitted += 1
                yield record
            heading = _text_of(item)
            if heading:
                depth = max(0, int(level or 0))
                del stack[depth:]
                stack.append(heading)
            continue

        if label not in _TEXT_LABELS:
            continue

        text = _text_of(item)
        if not text:
            continue
        body.append(text)
        if page is not None:
            first_page = page if first_page is None else first_page
            last_page = page

    for record in flush_tables():
        emitted += 1
        yield record

    record = flush_section()
    if record is not None:
        emitted += 1
        yield record

    if emitted == 0:
        markdown = (document.export_to_markdown() or "").strip()
        if markdown:
            yield Record(
                kind="generic_section",
                text=markdown,
                metadata={
                    "kind": "generic_section",
                    "content_type": "document",
                    "title": document_title,
                    "section": document_title,
                    "source_file": path.name,
                },
            )
            emitted = 1

    log.info("%s: %d generic Docling record(s)", path.name, emitted)