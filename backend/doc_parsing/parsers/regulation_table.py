"""
The maximum-study-duration table:
`Αναλυτικός_πίνακας_ανώτατης_διάρκειας_φοίτησης_ανά_ακαδ_έτος_5ετούς.pdf`.

WHY THIS ONE GETS ITS OWN PARSER
--------------------------------
It is small -- about a dozen rows -- and it would survive the generic chunker
without obviously breaking. It gets a parser anyway because of what a wrong
answer from it costs: this table says when a student is automatically deleted
from the register. "Μέχρι πότε πρέπει να τελειώσω;" is a question where a
plausible-sounding wrong year has consequences no other document in this
corpus can produce.

Two properties make the generic chunker unsafe here:

  * The entry-year column is a merged span. Several intake years share one
    deletion year and one legal-basis cell, and rows 2019-20 through 2016-17
    have no deletion year printed at all -- they inherit 2028-2029 from the
    2020-21 row above. Chunked as text, those rows arrive as bare years with
    no deletion date attached, and the model fills the gap.

  * The legal basis is a wall of statute text repeated per group. It is the
    justification, not the answer, and it dominates a chunk it shares with the
    year it justifies -- so retrieval on "2022-23" surfaces the statute and
    the number gets lost in it.

So: one atomic record per intake year, carrying its own deletion year, with
the statute text attached but clearly subordinate.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, loader
from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "regulation_table"

# Sixteen intake-year rows in the 2025-26 edition, including the catch-all
# "Όλα τα προηγούμενα ακαδ. έτη".
EXPECTED = {"regulation_row": (5, 60)}

_YEAR_RANGE = re.compile(r"\b(20\d{2})\s*[-–—/]\s*(20\d{2})\b")
_ALL_PREVIOUS = re.compile(r"ΟΛΑ ΤΑ ΠΡΟΗΓΟΥΜΕΝΑ")


def score(probe) -> float:
    """
    How confident this parser is that the probed document is the study-duration
    regulation table (0.0 - 1.0), based on its key phrases and tables.
    """
    if probe.document is None:
        return 0.0

    value = 0.0
    if probe.has_all("ΑΝΩΤΑΤΗΣ ΔΙΑΡΚΕΙΑΣ ΦΟΙΤΗΣΗΣ"):
        value += 0.5
    elif probe.has_any("ΑΝΩΤΑΤΗ ΔΙΑΡΚΕΙΑ ΦΟΙΤΗΣΗΣ", "ΔΙΑΓΡΑΦΗ"):
        value += 0.3

    if probe.has_any("ΑΚΑΔ. ΕΤΟΣ ΕΙΣΑΓΩΓΗΣ", "ΕΤΟΣ ΕΙΣΑΓΩΓΗΣ"):
        value += 0.3

    # Short and table-shaped: two pages, one table. Distinguishes it from the
    # study guide, which also discusses study duration in prose.
    if probe.n_pages <= 6 and probe.tables:
        value += 0.2

    if probe.n_pages >= 40:
        value -= 0.4

    return value


def _entry_year(cell: str) -> str | None:
    """
    Entry-year label of a table cell: 'YYYY-YYYY', 'προηγούμενα' for 'all previous', or None.
    """
    m = _YEAR_RANGE.search(cell)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    if _ALL_PREVIOUS.search(grids.strip_accents(cell).upper()):
        return "προηγούμενα"
    return None


def parse(path: str | Path) -> Iterator[Record]:
    """Parse the regulation table into one Record per row."""
    path = Path(path)
    document = loader.load(path)
    seen = 0

    for table in getattr(document, "tables", []) or []:
        rows = grids.table_grid(table)
        if not rows:
            continue

        # No usable column headers: this table's header is a three-line
        # sentence, not a set of role words. Columns are identified by content
        # instead -- the leftmost column that holds year ranges is the intake
        # year, and the next column that holds year ranges is the deletion
        # year. That is stable under a redesign in a way a position is not.
        year_columns = _columns_with_years(rows)
        if len(year_columns) < 2:
            continue
        entry_col, exit_col = year_columns[0], year_columns[1]

        filled = grids.forward_fill(rows, [exit_col])
        page = grids.table_page(table)

        for row in filled:
            if entry_col >= len(row):
                continue
            entry = _entry_year(row[entry_col])
            if not entry:
                continue
            deletion = _entry_year(row[exit_col]) if exit_col < len(row) else None
            if not deletion:
                continue

            basis = " ".join(
                grids.flatten(cell) for index, cell in enumerate(row)
                if index not in (entry_col, exit_col) and cell.strip()
            )

            metadata = {
                "kind": "regulation_row",
                "academic_year": entry,
                "deletion_year": deletion,
                "title": f"Ανώτατη διάρκεια φοίτησης — εισαγωγή {entry}",
                "content_type": "regulation",
            }

            text = (
                f"Φοιτητές με ακαδημαϊκό έτος εισαγωγής {entry} οφείλουν να "
                f"ολοκληρώσουν τις σπουδές τους έως και το ακαδημαϊκό έτος "
                f"{deletion}, συμπεριλαμβανομένης της επαναληπτικής "
                f"εξεταστικής περιόδου Σεπτεμβρίου. Μετά τη λήξη αυτή "
                f"επέρχεται αυτοδικαίως διαγραφή από το Τμήμα."
            )
            if basis:
                # Appended and labelled, so the statute is available to quote
                # without competing with the year for the embedding.
                text += f"\nΝομική βάση: {basis}"

            yield Record(kind="regulation_row", text=text,
                         metadata=metadata, page=page)
            seen += 1

    log.info("%s: %d regulation row(s)", path.name, seen)


def _columns_with_years(rows: list[list[str]]) -> list[int]:
    """Column indices holding at least two year ranges, left to right."""
    width = max((len(r) for r in rows), default=0)
    out = []
    for index in range(width):
        hits = sum(
            1 for row in rows
            if index < len(row) and _YEAR_RANGE.search(row[index])
        )
        if hits >= 2:
            out.append(index)
    return out