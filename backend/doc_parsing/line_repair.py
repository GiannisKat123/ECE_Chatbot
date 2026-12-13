"""
Recovering the line structure inside a table cell.

THE BUG THIS EXISTS FOR
-----------------------
`grids.split_stacked` expands one grid row into the several exams it actually
holds, and it does that by reading the newlines inside each cell. On real
docling output there are none. Docling assembles a cell from the text lines
that overlap its bounding box like this
(`models/stages/table_structure/table_structure_model_v2.py`):

    matched_texts.append(" ".join(overlapping))

Spaces, never newlines. So a row holding three exams arrives as

    3/9/2026 | ΠΕΜΠΤΗ | 9-12 15-18 18-21 | ΗΛ4 ΗΛ5 ΗΛ5 | <three titles> | ...

`split_stacked` sees no multi-line cell, splits nothing, and one record claims
three courses at three times in three rooms. That is the confidently-wrong
answer the whole package was written to prevent, and it shipped because the
tests faked the newlines instead of taking them from a real conversion.

WHY pdfplumber
--------------
The information is not lost, only discarded: it is in the PDF's text layer,
which pdfplumber reads directly. It is already a dependency here --
`funcs/extract_file_contents.py` uses it and `storage.verify_extractable`
depends on it at upload time.

Docling stays the router and the engine for prose, headings and reading order,
which is what it is good at and what the study guide needs. This module adds
back the one thing it drops.

WHY GEOMETRY AND NOT JUST NEWLINES
----------------------------------
Newlines alone are not enough, because a course title wraps. The 9th-semester
September table has a row whose cells hold 3, 3, 4 and 3 lines: three exams,
and one title that took two lines. Splitting by line index pairs the second
half of the first title with the second exam.

So sub-rows are found by vertical position:

  * the ANCHOR is the column with the FEWEST lines among those with more than
    one. A wrapped cell has more lines than there are sub-rows, never fewer,
    so the minimum is the true count. In this corpus the anchor is the time
    column, which never wraps.
  * each sub-row starts at its anchor line and runs until just before the next
    one. Boundaries at the anchor lines rather than at the midpoints between
    them: a wrapped title's second line sits below the midpoint, and midpoints
    put it in the following sub-row.
  * every other column's lines are assigned to the band they fall in and
    joined, which reunites the wrapped title inside its own sub-row.

Measured over the three exam schedules: 189 grid rows expand to 245 exams, and
the seven ragged rows resolve correctly.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Sequence

log = logging.getLogger(__name__)

# Two lines whose vertical centres are within this are the same line.
LINE_TOLERANCE = 2.0

# How far above an anchor line a band starts. Absorbs the small difference
# between where a time cell and a course cell sit on the same visual row.
BAND_TOLERANCE = 2.0

# Per-process cache, keyed by the same digest loader.py uses, so re-uploading
# an identical file under a new name costs nothing.
_cache: dict[str, dict[int, dict[str, list]]] = {}

# Full pdfplumber table matrices, kept separately from the per-cell line map
# above.  Weekly timetables must not combine Docling's column offsets with
# pdfplumber's cell contents: the two detectors can choose different vertical
# boundaries, which shifts a course into the wrong weekday.  A complete
# matrix from one detector keeps header, time and weekday cells in the same
# coordinate system.
_table_cache: dict[str, dict[int, list[list[list[str]]]]] = {}


def _build_table_grids(path: Path) -> dict[int, list[list[list[str]]]]:
    """Extract complete PDF table matrices, preserving cell line breaks."""
    try:
        import pdfplumber
    except ImportError:
        log.warning("pdfplumber is not installed; native PDF table grids are "
                    "unavailable. pip install pdfplumber")
        return {}

    pages: dict[int, list[list[list[str]]]] = {}
    try:
        with pdfplumber.open(str(path)) as pdf:
            for page_no, page in enumerate(pdf.pages, start=1):
                page_tables: list[list[list[str]]] = []
                for raw in page.extract_tables() or []:
                    width = max((len(row or []) for row in raw), default=0)
                    if not width:
                        continue
                    matrix: list[list[str]] = []
                    for raw_row in raw:
                        raw_row = list(raw_row or [])
                        row = [str(value or "").strip() for value in raw_row]
                        row.extend([""] * (width - len(row)))
                        if any(cell for cell in row):
                            matrix.append(row)
                    if matrix:
                        page_tables.append(matrix)
                pages[page_no] = page_tables
    except Exception:
        log.warning("Could not extract complete table grids from %s",
                    path.name, exc_info=True)
        return {}
    return pages


def table_grids_for(path: str | Path, page_no: int | None
                    ) -> list[list[list[str]]]:
    """
    Complete table matrices for one PDF page.

    The result comes wholly from pdfplumber.  Callers should use the entire
    matrix or not use it at all; mixing these cells with Docling column
    indices recreates the weekday-shift bug this function exists to prevent.
    """
    path = Path(path)
    if path.suffix.lower() != ".pdf" or page_no is None:
        return []
    from doc_parsing import loader
    try:
        key = loader.digest(path)
    except OSError:
        return []
    if key not in _table_cache:
        _table_cache[key] = _build_table_grids(path)
    return _table_cache[key].get(page_no, [])


def _cell_lines(page, bbox) -> list[tuple[float, str]]:
    """Words inside `bbox`, grouped into lines, each with its vertical centre."""
    x0, top, x1, bottom = bbox
    try:
        crop = page.crop((x0, top, x1, bottom), strict=False)
        words = crop.extract_words(use_text_flow=False)
    except Exception:
        return []

    grouped: dict[float, list] = defaultdict(list)
    for word in words:
        key = None
        for existing in grouped:
            if abs(existing - word["top"]) <= LINE_TOLERANCE:
                key = existing
                break
        grouped[key if key is not None else word["top"]].append(word)

    out: list[tuple[float, str]] = []
    for _, words_on_line in sorted(grouped.items()):
        words_on_line.sort(key=lambda w: w["x0"])
        text = " ".join(w["text"] for w in words_on_line).strip()
        if text:
            centre = sum(w["top"] + w["bottom"] for w in words_on_line) / (
                2 * len(words_on_line))
            out.append((centre, text))
    return out


def _key(text: str) -> str:
    """
    Lookup key for a cell: its text with ALL whitespace removed.

    Docling and pdfplumber tokenise the same glyphs differently. A room label
    printed with a kerning gap comes back from docling as two text cells and
    is space-joined into "HL 7", while pdfplumber reads one word, "HL7". Any
    key that preserves spacing therefore misses on exactly the cells this
    module exists to repair -- and it misses SILENTLY, leaving a stacked row
    unsplit, which is the original bug wearing a different hat.

    Removing whitespace entirely makes the two agree. It also merges cells
    that differ only in spacing; those are handled by the ambiguity check in
    `_build`, which drops a key whose line structure is not unique.
    """
    return "".join(str(text or "").split())


def _flat(lines: Sequence[tuple[float, str]]) -> str:
    """Join the texts of a group of lines and return their comparison key."""
    return _key(" ".join(t for _, t in lines))


def _build(path: Path) -> dict[int, dict[str, list]]:
    """
    page number -> {row text: [(cell text, its lines), ...]}.

    KEYED BY ROW, NOT BY CELL. The first version keyed each cell on its own
    text and dropped any key whose line structure was not unique -- which
    turned out to discard almost everything that mattered. A room cell reading
    two lines of the same room, or a time cell reading two slots, occurs on
    nearly every row of an exam table; the texts are identical and the
    vertical positions are not, so every one of them was treated as ambiguous
    and thrown away. The rows with the most sub-rows were the least likely to
    be repaired.

    A row's full text is effectively unique, and the y-coordinates within one
    row are the ones the band alignment needs anyway.

    Cells are matched back to docling's grid by text rather than by index,
    because docling's column boundaries need not agree with pdfplumber's.
    """
    try:
        import pdfplumber
    except ImportError:
        log.warning("pdfplumber is not installed; stacked table rows will not "
                    "be split. pip install pdfplumber")
        return {}

    pages: dict[int, dict[str, list]] = {}
    try:
        with pdfplumber.open(str(path)) as pdf:
            for index, page in enumerate(pdf.pages, start=1):
                lookup: dict[str, list] = {}
                for table in page.find_tables():
                    for row in table.rows:
                        cells = []
                        for bbox in row.cells:
                            lines = _cell_lines(page, bbox) if bbox else []
                            cells.append((_key(" ".join(t for _, t in lines)),
                                          lines))
                        row_key = _key("".join(k for k, _ in cells))
                        if not row_key:
                            continue
                        # A row repeated verbatim on one page is genuinely
                        # ambiguous; there is nothing to choose between them.
                        if row_key in lookup and lookup[row_key] != cells:
                            lookup[row_key] = None
                        else:
                            lookup.setdefault(row_key, cells)
                pages[index] = {k: v for k, v in lookup.items() if v}
    except Exception:
        log.warning("Could not read %s with pdfplumber; stacked rows will not "
                    "be split", path.name, exc_info=True)
        return {}

    return pages


def lookup_for(path: str | Path, page_no: int | None) -> dict[str, list]:
    """The line map for one page. Empty dict when unavailable."""
    path = Path(path)
    if path.suffix.lower() != ".pdf" or page_no is None:
        return {}

    from doc_parsing import loader
    try:
        key = loader.digest(path)
    except OSError:
        return {}

    if key not in _cache:
        _cache[key] = _build(path)
    return _cache[key].get(page_no, {})


# ---------------------------------------------------------------------------

def expand_row(raw: Sequence[str], lookup: dict[str, list]) -> list[list[str]]:
    """
    One grid row -> the sub-rows it holds. See the module docstring.

    Falls back to returning the row unchanged when no cell has recoverable
    line structure, which is the correct answer for an ordinary single row and
    the safe answer for a row this could not resolve.
    """
    row_key = _key("".join(str(c or "") for c in raw))
    entry = lookup.get(row_key)

    cells: list[list[tuple[float, str]]] = []
    if entry:
        # Match each docling cell to a pdfplumber cell by text, consuming
        # matches left to right so two columns holding the same string do not
        # both take the first one.
        remaining = list(entry)
        for value in raw:
            key = _key(value)
            picked = None
            for position, (cell_key, lines) in enumerate(remaining):
                if cell_key == key:
                    picked = lines
                    remaining.pop(position)
                    break
            flat = " ".join(str(value or "").split())
            cells.append(list(picked) if picked
                         else ([(0.0, flat)] if flat else []))
    else:
        for value in raw:
            flat = " ".join(str(value or "").split())
            cells.append([(0.0, flat)] if flat else [])

    counts = [len(c) for c in cells]

    # AT LEAST TWO COLUMNS MUST AGREE on a line count before anything is
    # split. One multi-line column among single-line neighbours is a wrapped
    # value, not a stacked row.
    #
    # Without this the parser split a wrapping title into separate exams:
    # "ΕΞΕΤΑΣΗ ΕΡΓΑΣΙΩΝ / ΨΗΦΙΑΚΑ ΚΥΚΛΩΜΑΤΑ & ΣΥΣΤΗΜΑΤΑ" is one exam printed
    # on two lines and became two records, the second of which had a course
    # title that is not a course. A two-line examiner cell
    # ("ΑΝΤΩΝΑΚΟΠΟΥΛΟΣ/ / ΦΑΚΩΤΑΚΗΣ") duplicated its exam the same way.
    #
    # It is the same rule the newline-based `grids.split_stacked` already
    # applied and that this function dropped when it moved to geometry: when
    # in doubt, join. A joined record is readable; a wrongly split one invents
    # an exam.
    tally: dict[int, int] = {}
    for n in counts:
        if n > 1:
            tally[n] = tally.get(n, 0) + 1
    agreed = [n for n, seen in tally.items() if seen >= 2]
    if not agreed:
        return [[" ".join(t for _, t in c) for c in cells]]

    # The smallest agreed count is the true number of sub-rows: a wrapped cell
    # has MORE lines than there are sub-rows, never fewer.
    height = min(agreed)
    anchor = next(i for i, n in enumerate(counts) if n == height)
    anchor_ys = [y for y, _ in cells[anchor]]
    bounds = [y - BAND_TOLERANCE for y in anchor_ys[1:]]

    def band_of(y: float) -> int:
        """
        Index of the band (between consecutive ``bounds``) that a y coordinate falls into.
        """
        for index, bound in enumerate(bounds):
            if y < bound:
                return index
        return len(bounds)

    out: list[list[str]] = []
    for index in range(height):
        piece: list[str] = []
        for cell in cells:
            if not cell:
                piece.append("")
            elif len(cell) == 1:
                # Not stacked: a merged date or weekday belongs to every
                # sub-row, so it repeats rather than landing in one of them.
                piece.append(cell[0][1])
            else:
                piece.append(" ".join(t for y, t in cell if band_of(y) == index))
        out.append(piece)
    return out


def restore(raw: Sequence[str], lookup: dict[str, list]) -> list[str]:
    """
    The same row with each cell's line breaks put back, nothing split.

    `expand_row` is for record tables, where the lines of a row are separate
    records. A weekly timetable is a matrix: the lines inside one cell are the
    course, its lecturer and its room, and they belong together. What that
    parser needs is not the split but the newlines docling discarded, so the
    "last line is the lecturer" rule has a last line to look at.
    """
    row_key = _key("".join(str(c or "") for c in raw))
    entry = lookup.get(row_key)
    if not entry:
        return [" ".join(str(c or "").split()) for c in raw]

    remaining = list(entry)
    out: list[str] = []
    for value in raw:
        key = _key(value)
        picked = None
        for position, (cell_key, lines) in enumerate(remaining):
            if cell_key == key:
                picked = lines
                remaining.pop(position)
                break
        if picked:
            out.append("\n".join(text for _, text in picked))
        else:
            out.append(" ".join(str(value or "").split()))
    return out


def clear() -> None:
    """Drop the cache. Used by tests."""
    _cache.clear()
    _table_cache.clear()
