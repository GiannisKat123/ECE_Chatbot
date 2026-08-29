"""Reading a table by meaning rather than by position.

A parser says which columns it needs and how they might be spelled; this
module finds them. That is the difference between a parser that survives a
new edition of a document and one that does not:

* the header is looked up anywhere in the first few rows, so a title row above
  the header stops mattering;
* a header cell matches on its normalised form, and on prefix and containment,
  so "ΗΜΕΡΟΜΗΝΙΑ", "ΗΜΕΡ/ΝΙΑ", "ΗΜΕΡΟΜΗΝΙΑ ΕΞΕΤΑΣΗΣ" and the misspelled
  "ΗΜΕΡΝΙΑ" that is actually in the current PDFs all resolve to `date`;
* when the header maps nothing useful -- it was reworded, or the table has no
  header at all -- columns are inferred from what the cells CONTAIN. A column
  where most values look like `12/09/2026` is the date column whatever it is
  called.

Nothing here knows about exams, courses or Greek beyond the normalisation the
rest of the codebase already applies.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Iterator, Mapping, Sequence

from funcs.rag.normalize import norm_text

from .docmodel import Cell, Table

log = logging.getLogger(__name__)

MAX_HEADER_SCAN = 4         # rows to look at before giving up on a header
MIN_ALIAS_OVERLAP = 4       # chars, below which containment is not evidence


@dataclass(frozen=True)
class Column:
    """One column a parser wants, and the ways it might be written."""
    name: str
    aliases: tuple[str, ...] = ()
    detect: Callable[[str], bool] | None = None   # content test, for inference
    required: bool = False

    def alias_keys(self) -> tuple[str, ...]:
        return tuple(_key(a) for a in (self.name,) + self.aliases if _key(a))


@dataclass
class Row:
    """One logical row, keyed by canonical column name."""
    values: dict[str, str] = field(default_factory=dict)
    cells: dict[str, Cell] = field(default_factory=dict)
    index: int = 0
    page: int | None = None

    def get(self, name: str, default: str = "") -> str:
        value = self.values.get(name)
        return value.strip() if value else default

    def __getitem__(self, name: str) -> str:
        return self.get(name)

    def __contains__(self, name: str) -> bool:
        return bool(self.get(name))

    def spanning_text(self, *names: str) -> str:
        """The row's text across `names`, each merged cell counted once.

        A sentence written across merged columns -- "Σύμφωνα με το πρόγραμμα
        των Η/Υ" spans ΗΜΕΡ/ΝΙΑ through ΑΙΘΟΥΣΑ -- is one Cell occupying four
        positions. Joining the four column values repeats it; joining the
        unique cells reads it back whole.
        """
        seen: set[int] = set()
        parts: list[str] = []
        for name in (names or tuple(self.values)):
            cell = self.cells.get(name)
            text = self.get(name)
            if not text:
                continue
            marker = id(cell) if cell is not None else -1
            if marker in seen:
                continue
            seen.add(marker)
            parts.append(text)
        return " ".join(parts).strip()

    def is_blank(self) -> bool:
        return not any(v.strip() for v in self.values.values())


@dataclass
class Mapping_:
    """Which grid column holds which canonical column."""
    header_row: int
    columns: dict[int, str]
    inferred: bool = False

    def names(self) -> set[str]:
        return set(self.columns.values())


# ==========================================================================
# header detection
# ==========================================================================

def _key(text: str) -> str:
    """Fold a header cell to a comparison key: accents, case and punctuation
    all removed, because every one of them varies between editions."""
    return re.sub(r"[^Α-ΩA-Z0-9]", "", norm_text(text or ""))


def map_header(cells: Sequence[str], columns: Sequence[Column]) -> dict[int, str]:
    """Match one row of header cells against the wanted columns.

    Exact key first, then prefix, then containment -- in that order across the
    whole row, so a weaker match never beats a stronger one on another column.
    """
    keys = [_key(c) for c in cells]
    out: dict[int, str] = {}
    taken: set[str] = set()

    def claim(idx: int, name: str) -> None:
        if idx not in out and name not in taken:
            out[idx] = name
            taken.add(name)

    for test in (_exact, _prefix, _contains):
        for column in columns:
            if column.name in taken:
                continue
            for idx, key in enumerate(keys):
                if not key or idx in out:
                    continue
                if test(key, column.alias_keys()):
                    claim(idx, column.name)
                    break
    return out


def _exact(key: str, aliases: Sequence[str]) -> bool:
    return key in aliases


def _prefix(key: str, aliases: Sequence[str]) -> bool:
    return any(a and (key.startswith(a) or a.startswith(key)) for a in aliases)


def _contains(key: str, aliases: Sequence[str]) -> bool:
    return any(a and len(a) >= MIN_ALIAS_OVERLAP and (a in key or key in a)
               for a in aliases)


def find_mapping(table: Table, columns: Sequence[Column],
                 scan: int = MAX_HEADER_SCAN) -> Mapping_ | None:
    """Locate the header row and map its cells, or infer from content."""
    required = {c.name for c in columns if c.required}
    best: Mapping_ | None = None

    for row_index in range(min(scan, table.n_rows)):
        mapped = map_header(table.row_texts(row_index), columns)
        if not mapped:
            continue
        candidate = Mapping_(header_row=row_index, columns=mapped)
        if required <= candidate.names():
            return candidate
        if best is None or len(mapped) > len(best.columns):
            best = candidate

    inferred = infer_mapping(table, columns)
    if inferred and required <= inferred.names():
        if best is not None:
            # A partially-matching header plus inference beats either alone.
            merged = dict(inferred.columns)
            merged.update({i: n for i, n in best.columns.items()
                           if n not in set(merged.values())})
            return Mapping_(header_row=best.header_row, columns=merged,
                            inferred=True)
        return inferred

    if best is not None and required <= best.names():
        return best
    return None


def infer_mapping(table: Table, columns: Sequence[Column],
                  threshold: float = 0.5) -> Mapping_ | None:
    """Assign columns by what the cells contain.

    The safety net for the day a header is reworded or dropped. A column is
    claimed only if more than `threshold` of its non-empty cells satisfy the
    detector, and each detector claims at most one column -- its best one --
    so two date-shaped columns cannot both become `date`.
    """
    detectors = [c for c in columns if c.detect is not None]
    if not detectors or table.n_rows < 2:
        return None

    body = list(range(1, table.n_rows))
    scores: dict[str, list[tuple[float, int]]] = {}
    for column in detectors:
        for col_index in range(table.n_cols):
            values = [table.grid[r][col_index].text
                      for r in body
                      if col_index < len(table.grid[r])
                      and table.grid[r][col_index].text]
            if len(values) < 2:
                continue
            hits = sum(1 for v in values if column.detect(v))
            ratio = hits / len(values)
            if ratio > threshold:
                scores.setdefault(column.name, []).append((ratio, col_index))

    columns_out: dict[int, str] = {}
    for name, candidates in sorted(scores.items(),
                                   key=lambda kv: -max(kv[1])[0]):
        for _, col_index in sorted(candidates, reverse=True):
            if col_index not in columns_out:
                columns_out[col_index] = name
                break
    if not columns_out:
        return None
    log.info("table on page %s: columns inferred from content (%s)",
             table.page, ", ".join(sorted(columns_out.values())))
    return Mapping_(header_row=0, columns=columns_out, inferred=True)


# ==========================================================================
# reading rows
# ==========================================================================

def read(table: Table, columns: Sequence[Column],
         split_on: Sequence[str] = (), scan: int = MAX_HEADER_SCAN
         ) -> Iterator[Row]:
    """Yield one Row per logical row, or None-free nothing if the table does
    not match. `split_on` names the columns that anchor a stacked row."""
    mapping = find_mapping(table, columns, scan)
    if mapping is None:
        return
    yield from read_with(table, mapping, split_on)


def read_with(table: Table, mapping: Mapping_,
              split_on: Sequence[str] = ()) -> Iterator[Row]:
    for row_index in range(mapping.header_row + 1, table.n_rows):
        grid_row = table.grid[row_index]
        cells: dict[str, Cell] = {}
        for col_index, name in mapping.columns.items():
            if col_index < len(grid_row):
                cells[name] = grid_row[col_index]
        if not cells:
            continue
        for sub in split_cells(cells, split_on, row_index, table.page):
            if not sub.is_blank():
                yield sub


def split_cells(cells: Mapping[str, Cell], split_on: Sequence[str],
                index: int, page: int | None) -> list[Row]:
    """One grid row into one or more logical rows.

    A schedule stacks several exams inside one bordered row: the ΩΡΑ cell holds
    three lines and so does ΜΑΘΗΜΑ. The anchor column decides how many logical
    rows there are; every other column's lines are assigned to the anchor line
    they sit beside (by vertical position when the backend recorded one, by
    order when it did not). A column holding a single line applies to all of
    them, which is how a merged date cell above three exams is meant to read.
    """
    anchor: Cell | None = None
    for name in split_on:
        cell = cells.get(name)
        if cell is not None and len(cell.lines) > 1:
            anchor = cell
            break
    if anchor is None:
        return [Row(values={n: c.text for n, c in cells.items()},
                    cells=dict(cells), index=index, page=page)]

    n = len(anchor.lines)
    tops = [l.top for l in anchor.lines]
    positional = all(t is not None for t in tops)
    bounds = ([t - 2.0 for t in tops] + [float("inf")]) if positional else []

    rows: list[Row] = []
    for i in range(n):
        values: dict[str, str] = {}
        for name, cell in cells.items():
            lines = cell.lines
            if len(lines) == 1:
                # One line under several anchors: a merged cell, meant for all.
                values[name] = lines[0].text
                continue
            if positional and all(l.top is not None for l in lines):
                picked = [l.text for l in lines
                          if bounds[i] <= l.top < bounds[i + 1]]
            elif len(lines) == n:
                picked = [lines[i].text]
            else:
                picked = [l.text for l in lines] if i == 0 else []
            values[name] = " ".join(picked).strip()
        rows.append(Row(values=values, cells=dict(cells), index=index, page=page))
    return rows


def fill_down(rows: Iterator[Row] | Sequence[Row], names: Sequence[str],
              within: Callable[[Row, Row], bool] | None = None) -> Iterator[Row]:
    """Carry a blank cell's value down from the row above.

    A blank ΩΡΑ on a continuation row means "the same slot as the row above";
    the table merged the cell and the border was the only thing saying so.
    `within` limits how far a value may travel -- the exam parser inherits a
    time only inside the same date, so a new day cannot silently adopt the
    previous day's hours.
    """
    previous: Row | None = None
    for row in rows:
        if previous is not None:
            for name in names:
                if not row.get(name) and previous.get(name):
                    if within is None or within(previous, row):
                        row.values[name] = previous.values[name]
        yield row
        previous = row


# ==========================================================================
# ready-made detectors
# ==========================================================================

DATE_RE = re.compile(r"\b\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}\b")
TIME_RE = re.compile(r"\b\d{1,2}\s*[:.]?\d{0,2}\s*[-–—]\s*\d{1,2}\s*[:.]?\d{0,2}\b")
CODE_RE = re.compile(r"\b[A-ZΑ-Ω]{2,6}[_\s-]?[A-ZΑ-Ω0-9]{1,4}\d{2,4}\b")


def looks_like_date(text: str) -> bool:
    return bool(DATE_RE.search(text))


def looks_like_time(text: str) -> bool:
    return bool(TIME_RE.search(text))


def looks_like_code(text: str) -> bool:
    return bool(CODE_RE.search(norm_text(text)))


def looks_like_weekday(text: str, names: Sequence[str]) -> bool:
    folded = norm_text(text)
    return any(name in folded for name in names)