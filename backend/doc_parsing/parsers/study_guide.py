"""
The undergraduate study guide (Οδηγός Προπτυχιακών Σπουδών), ~134 pages.

WHERE THE STRUCTURE COMES FROM
------------------------------
The guide is a Word export with a tagged PDF structure tree: H1/H2/H3 for
headings, P for paragraphs, L/LI for lists, and Table/TR/TH/TD for tables,
one TR per printed row and one TD per cell. That tree is the author's own
structure, so this parser reads it instead of reconstructing structure from
layout:

  * a course row is a TR, so its code, title, hours, ECTS and lecturers cannot
    drift onto the neighbouring course the way they did when docling's grid
    was read (cells out of order, rows merged into their neighbours);
  * section boundaries are the document's own headings, not font-size guesses;
  * the Τομείς rosters ("Διευθυντής:<tab>Θεοδωρίδης Γεώργιος") are one P per
    printed line, so a label stays with its value.

Text is taken by POSITION from the characters each node owns, not in
content-stream order. Word writes some runs out of order ("28/08/202 24/0
/2026 6 -" for "28/08/2026 - 24/09/2026"; "ΤΕΥΘΥΝΣΗ KA" for "KAΤΕΥΘΥΝΣΗ"), and
sorting the node's characters on the page undoes that.

If the PDF has no structure tree (a re-export that drops tags), `parse` raises.
ingestion.build_chunks treats a parser exception as "use the generic
chunker", which is the right outcome: searchable, metadata degraded.

Needs pdfplumber (for the structure tree and per-character positions).

RECORD KINDS
------------
    guide_section    one per section of prose, under the document's heading
                     path ("Κανονισμός Σπουδών > Διπλωματική Εργασία"). Short
                     bold paragraphs that Word styled as text rather than as
                     headings ("Κατατάξεις", "Χαρακτηρισμός Βαθμού
                     Διπλώματος") start sub-sections. Tables inside prose
                     (the academic calendar, the course-declaration rules,
                     the postgraduate programmes) are rendered into the
                     section's text, one row per line. Also one record per
                     Τομέας, with its director, members and labs as fields.

    curriculum_row   one course as listed in one semester of one κατεύθυνση
                     (or of the common core). ECE_ΑΚ705 is offered in three
                     κατευθύνσεις and so has three rows; that is the fact
                     "ποια μαθήματα έχει το 7ο εξάμηνο της κατεύθυνσης Χ"
                     needs.

    course_syllabus  one per course in "Περιεχόμενο Μαθημάτων", keyed by the
                     same course_code as the curriculum rows.

    staff_contact    one per person: the "Τηλέφωνα και Διευθύνσεις" table
                     (telephone, email, staff category) merged with the
                     "Μέλη Δ.Ε.Π." list (rank, degrees, research area) and the
                     Τομείς (sector and lab director roles).

COURSE CODES
------------
The guide prints the same code in two scripts: ECE_ΑΚ701 in the curriculum
and ECE_AK701 in the syllabus; ECE_Y101 next to ECE_Υ104. Records carry one
`course_code` per course so the three kinds join: every Latin letter that has
a Greek twin is written in Greek, except in codes the document never prints
with a Greek letter at all (ECE_IMP01 stays Latin). The code as printed is
kept in `course_code_printed`.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "study_guide"

# Measured on the 2026-27 edition: 59 guide sections (55 prose + 4 Τομείς),
# 323 curriculum rows, 133 syllabi, 51 people. The bands allow a reorganised
# edition -- a κατεύθυνση added or dropped, courses renumbered -- and still
# catch the failure that matters, a tag tree that stops yielding its tables.
EXPECTED = {
    "guide_section": (35, 120),
    "curriculum_row": (250, 450),
    "course_syllabus": (100, 200),
    "staff_contact": (35, 90),
}


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------

def score(probe) -> float:
    """
    How confident this parser is that the document is the undergraduate study guide PDF (0.0 - 1.0).
    """
    if probe.suffix != ".pdf" or probe.document is None:
        return 0.0

    value = 0.0
    if probe.has_any("ΟΔΗΓΟΣ ΠΡΟΠΤΥΧΙΑΚΩΝ ΣΠΟΥΔΩΝ", "ΟΔΗΓΟΣ ΣΠΟΥΔΩΝ"):
        value += 0.45

    # The table of contents is on p.2, well inside the probe's text.
    chapters = ("ΚΑΝΟΝΙΣΜΟΣ ΣΠΟΥΔΩΝ", "ΠΕΡΙΕΧΟΜΕΝΟ ΜΑΘΗΜΑΤΩΝ",
                "ΔΙΠΛΩΜΑΤΙΚΗ ΕΡΓΑΣΙΑ", "ΠΡΑΚΤΙΚΗ ΑΣΚΗΣΗ", "ΤΟΜΕΙΣ")
    value += 0.05 * sum(probe.has_any(c) for c in chapters)

    # Length is a real signal here and nowhere else: the schedules are 5-9
    # pages, the regulation table 2, this ~134.
    if probe.n_pages >= 40:
        value += 0.3
    elif probe.n_pages >= 20:
        value += 0.1

    if probe.has_any("ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΕΩΝ", "ΩΡΟΛΟΓΙΟ ΠΡΟΓΡΑΜΜΑ"):
        value -= 0.3

    return value


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------

def _fold(text: str) -> str:
    """Accent-stripped upper case."""
    text = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in text if unicodedata.category(c) != "Mn").upper()


_LATIN_TO_GREEK = str.maketrans("ABEZHIKMNOPTXY", "ΑΒΕΖΗΙΚΜΝΟΡΤΧΥ")
_GREEK_TO_LATIN = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΧΥ", "ABEZHIKMNOPTXY")


def _gfold(text: str) -> str:
    """Folded, with Latin look-alikes read as Greek: "KAΤΕΥΘΥΝΣΗ", "7O"."""
    return _fold(text).translate(_LATIN_TO_GREEK)


def _flat(text: str) -> str:
    """
    One line. A word broken at a line end is rejoined ("Ηλεκτρο-" /
    "μαγνητικά"); a hyphen before a capital is a real one and keeps it
    ("ΗΛΕΚΤΡΟΤΕΧΝΙΚΑ ΥΛΙΚΑ-" / "ΗΠΙΕΣ ΜΟΡΦΕΣ ΕΝΕΡΓΕΙΑΣ").
    """
    text = re.sub(r"(\w)-\n([a-zα-ωά-ώ])", r"\1\2", text or "")
    text = re.sub(r"(\w)-\n(\w)", r"\1-\2", text)
    return re.sub(r"\s+", " ", text).strip()


# "ECE_ΑΚ701", "ECE_AK701", "ECE_ IMP02", "ECE_ΚΔΕ1030"
_CODE_RE = re.compile(r"ECE\s*_\s*([A-Za-zΑ-Ωα-ω]{1,4})\s*(\d{2,4})")


def _code_key(letters: str, digits: str) -> str:
    """
    Comparison key for a course code: 'ECE_' + folded letters (Greek look-alikes to Latin) + digits.
    """
    return f"ECE_{_fold(letters).translate(_GREEK_TO_LATIN)}{digits}"


class _Codes:
    """
    One canonical spelling per course code, decided from the whole document:
    Greek wherever the document ever prints the code with a Greek letter, as
    printed where it never does (ECE_IMP01..05 are Latin throughout).
    """

    def __init__(self, full_text: str):
        """Remember which course codes the guide prints with Greek letters."""
        self._greek = {
            _code_key(m.group(1), m.group(2))
            for m in _CODE_RE.finditer(full_text)
            if re.search(r"[Α-Ωα-ω]", m.group(1))
        }

    def canonical(self, letters: str, digits: str) -> str:
        """
        Canonical spelling of a course code, keeping Greek letters where the guide uses them.
        """
        if _code_key(letters, digits) in self._greek:
            return f"ECE_{_fold(letters).translate(_LATIN_TO_GREEK)}{digits}"
        return f"ECE_{_fold(letters)}{digits}"

    def find(self, text: str) -> list[tuple[str, str]]:
        """(canonical, as printed) for each code in the text, in order."""
        return [(self.canonical(m.group(1), m.group(2)),
                 re.sub(r"\s+", "", m.group(0)))
                for m in _CODE_RE.finditer(text or "")]


# ---------------------------------------------------------------------------
# the tagged structure
# ---------------------------------------------------------------------------

@dataclass
class Block:
    """One top-level element of the structure tree, in reading order."""
    type: str                 # H1 H2 H3 P L Table
    node: dict
    text: str                 # positional text, line breaks kept
    page: int | None
    bold: bool

    @property
    def flat(self) -> str:
        """The block's text as a single line."""
        return _flat(self.text)


class _Tagged:
    """The PDF's structure tree, with each node's text read by position."""

    _CONTAINERS = {"Document", "Sect", "Part", "Art", "Div", "NonStruct",
                   "Private"}
    _SKIP = {"TOC", "TOCI", "Figure", "Artifact"}

    def __init__(self, path: Path):
        """Open the PDF with pdfplumber and read its structure tree (the PDF's tags)."""
        import pdfplumber
        from pdfplumber.utils import extract_text

        self._extract = extract_text
        self.pdf = pdfplumber.open(str(path))
        try:
            tree = self.pdf.structure_tree
        except Exception as exc:  # noqa: BLE001
            self.pdf.close()
            raise ValueError(f"{path.name}: unreadable structure tree ({exc})")
        if not tree:
            self.pdf.close()
            raise ValueError(
                f"{path.name}: the PDF carries no structure tree; this parser "
                "reads the tagged Word export and cannot run without it")
        self.tree = tree
        self.chars: dict = defaultdict(list)
        for page in self.pdf.pages:
            for char in page.chars:
                if char.get("mcid") is not None:
                    self.chars[(page.page_number, char["mcid"])].append(char)

    def close(self) -> None:
        """Close the PDF file."""
        self.pdf.close()

    def node_chars(self, node, out=None) -> list:
        """Characters belonging to a structure node and all its children."""
        out = [] if out is None else out
        page = node.get("page_number")
        for mcid in node.get("mcids") or []:
            out.extend(self.chars.get((page, mcid), []))
        for child in node.get("children") or []:
            self.node_chars(child, out)
        return out

    def text(self, node=None, chars=None) -> str:
        """Text by position, page by page. Line breaks are kept."""
        chars = self.node_chars(node) if chars is None else chars
        parts = []
        for page in sorted({c["page_number"] for c in chars}):
            on_page = [c for c in chars if c["page_number"] == page]
            # y_tolerance 5 keeps a subscript on its line: Z_bus is printed
            # with "bus" 3-4 pt lower and otherwise reads "Z . bus".
            parts.append(self._extract(on_page, x_tolerance=1.5, y_tolerance=5))
        return "\n".join(p for p in parts if p).strip()

    def blocks(self) -> Iterator[Block]:
        """
        Content blocks (headings, paragraphs, tables, ...) in reading order, from the PDF's structure tree.
        """
        def walk(node):
            """
            Yield blocks under a node, descending into container nodes and skipping ignored ones.
            """
            for child in node.get("children") or []:
                kind = child.get("type")
                if kind in self._CONTAINERS:
                    yield from walk(child)
                elif kind not in self._SKIP:
                    yield child

        for root in self.tree:
            nodes = walk(root) if root.get("type") in self._CONTAINERS else [root]
            for node in nodes:
                chars = self.node_chars(node)
                if not chars:
                    continue
                visible = [c for c in chars if c["text"].strip()]
                yield Block(
                    type=node.get("type"),
                    node=node,
                    text=self.text(chars=chars),
                    page=min(c["page_number"] for c in chars),
                    bold=bool(visible) and all(
                        "BOLD" in c["fontname"].upper() for c in visible),
                )

    @staticmethod
    def _walk(node):
        """Yield a node and all its descendants, depth first."""
        yield node
        for child in node.get("children") or []:
            yield from _Tagged._walk(child)

    def rows(self, table_node) -> list[list[dict]]:
        """Each TR as its list of TH/TD nodes."""
        return [[c for c in node.get("children") or []
                 if c.get("type") in ("TH", "TD")]
                for node in self._walk(table_node) if node.get("type") == "TR"]

    def page_of(self, node) -> int | None:
        """First page a structure node appears on, or None."""
        chars = self.node_chars(node)
        return min(c["page_number"] for c in chars) if chars else None


# ---------------------------------------------------------------------------
# parse
# ---------------------------------------------------------------------------

def parse(path: str | Path) -> Iterator[Record]:
    """
    Parse the study guide into Records: sections of prose, curriculum rows
    (one per course), sectors and their labs, course syllabi, and staff contacts.
    """
    path = Path(path)
    doc = _Tagged(path)
    try:
        blocks = list(doc.blocks())
        codes = _Codes("\n".join(b.text for b in blocks))
        records = _Guide(doc, codes).run(blocks)
    finally:
        doc.close()

    counts = Counter(r.kind for r in records)
    log.info("%s: %s", path.name,
             ", ".join(f"{k}={counts.get(k, 0)}" for k in EXPECTED))
    yield from records


# Chapters with a reader of their own, by folded H1 text.
_CH_STAFF = "ΜΕΛΗ Δ.Ε.Π."
_CH_SECTORS = "ΤΟΜΕΙΣ"
_CH_SYLLABI = "ΠΕΡΙΕΧΟΜΕΝΟ ΜΑΘΗΜΑΤΩΝ"


class _Guide:
    """Walks the blocks once and hands each chapter to its reader."""

    def __init__(self, doc: _Tagged, codes: _Codes):
        """Set up the collectors for each kind of content in the guide."""
        self.doc = doc
        self.sections = _Sections()
        self.curriculum = _Curriculum(doc, codes)
        self.sectors = _Sectors()
        self.staff = _Staff(doc)
        self.syllabi = _Syllabi(codes)

    def run(self, blocks: list[Block]) -> list[Record]:
        """Send every block to the collector it belongs to and return all Records."""
        chapter = ""
        subheads = _subheadings(blocks)
        for index, block in enumerate(blocks):
            if block.type in ("H1", "H2", "H3"):
                title = block.flat
                if not title:
                    continue            # Word's empty heading paragraphs
                if block.type == "H1":
                    chapter = _fold(title)
                    self.syllabi.flush()
                self.sections.heading(int(block.type[1]), title, block.page)
                continue

            if block.type == "Table":
                self._table(block)
                continue

            # "1Ο ΕΞΑΜΗΝΟ" above a core-semester table is state, not prose.
            if self.curriculum.caption(block):
                continue

            if chapter.startswith(_CH_STAFF):
                self.staff.profile_block(block)
            elif chapter.startswith(_CH_SECTORS) and self.sectors.block(block):
                pass
            elif chapter.startswith(_CH_SYLLABI):
                self.syllabi.block(block)
            else:
                self.sections.block(block, index in subheads)

        self.syllabi.flush()
        self.staff.add_sector_roles(self.sectors.sectors)
        curriculum = self.curriculum.records()
        return (self.sections.records() + self.sectors.records() + curriculum
                + self.syllabi.records(curriculum) + self.staff.records())

    def _table(self, block: Block) -> None:
        """
        Route a table to the curriculum, staff or section collector depending on its headers.
        """
        rows = self.doc.rows(block.node)
        head = _fold(" ".join(self.doc.text(c) for row in rows[:6] for c in row))
        if "ΚΩΔΙΚΟΣ" in head and "ΤΙΤΛΟΣ" in head:
            self.curriculum.table(rows)
        elif self.curriculum.columns and any(
                rows_ and _CODE_RE.search(self.doc.text(rows_[0]))
                for rows_ in rows):
            # A headerless piece of the programme: each κατεύθυνση ends with
            # a three-row table "10Ο ΕΞΑΜΗΝΟ / ΔΙΠΛΩΜΑΤΙΚΗ ΕΡΓΑΣΙΑ /
            # ECE_ΚΔΕ1030", laid out like the table before it.
            self.curriculum.table(rows)
        elif "ΟΝΟΜΑΤΕΠΩΝΥΜΟ" in head and ("ΤΗΛΕΦΩΝ" in head
                                          or "ΤΑΧΥΔΡΟΜΕΙΟΥ" in head):
            self.staff.contact_table(rows)
        else:
            self.sections.table(rows, self.doc, block.page)


# ---------------------------------------------------------------------------
# prose sections
# ---------------------------------------------------------------------------

# A bold paragraph this short that does not end a sentence is a heading Word
# styled as text: "Κατατάξεις", "Πρόεδρος", "Χαρακτηρισμός Βαθμού Διπλώματος".
_SUBHEAD_MAX = 90
_BULLET = re.compile(r"^([•▪●○■❖\-–]|\d+(\.\d+)*[.)]|[α-ωa-z]\))\s")


@dataclass
class _Section:
    """
    A run of text under one heading path.

    Attributes:
        path:      Headings above the section, outermost first.
        page:      First page.
        lines:     Text lines.
        last_page: Last page.
    """
    path: list[str]
    page: int | None
    lines: list[str] = field(default_factory=list)
    last_page: int | None = None


class _Sections:
    """Collects prose into sections, tracking the heading stack."""
    def __init__(self):
        """Start with no open headings and an empty first section."""
        # (level, title, is a real H1-H3 heading)
        self.stack: list[tuple[int, str, bool]] = []
        self.done: list[_Section] = []
        self.current = _Section(path=[], page=1)

    def _open(self, page) -> None:
        """
        Close the current section (if it has text) and start a new one at the current heading path.
        """
        if self.current.lines:
            self.done.append(self.current)
        self.current = _Section(path=[t for _, t, _ in self.stack], page=page)

    def heading(self, level: int, title: str, page) -> None:
        """
        Open a heading at ``level`` (closing same-level or deeper ones) and start a new section.
        """
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, title, True))
        self._open(page)

    def block(self, block: Block, subheading: bool = False) -> None:
        """
        Add a block's text to the current section; a bold sub-heading opens a sub-section.
        """
        text = block.flat
        if not text:
            return
        if subheading:
            # One level below the deepest REAL heading, so consecutive
            # pseudo-headings are siblings ("Πρόεδρος", "Αντιπρόεδρος",
            # "Συνέλευση") rather than each nesting under the one before.
            depth = max([lvl for lvl, _, real in self.stack if real],
                        default=0) + 1
            while self.stack and self.stack[-1][0] >= depth:
                self.stack.pop()
            self.stack.append((depth, text, False))
            self._open(block.page)
            return
        if block.type == "L":
            text = "\n".join(_join_list_lines(block.text))
        self.current.lines.append(text)
        self.current.last_page = block.page

    def table(self, rows, doc: _Tagged, page) -> None:
        """A table inside prose, rendered into the section's text."""
        self.current.lines.extend(_render_table(rows, doc))
        self.current.last_page = page

    def records(self) -> list[Record]:
        """One 'guide_section' Record per collected section."""
        if self.current.lines:
            self.done.append(self.current)
        self.current = _Section(path=[], page=None)
        out = []
        for section in self.done:
            body = "\n".join(section.lines).strip()
            title = section.path[-1] if section.path else "Οδηγός Σπουδών"
            out.append(Record(
                kind="guide_section",
                text=f"{title}\n{body}",
                metadata={
                    "kind": "guide_section",
                    "section": " > ".join(section.path) or title,
                    "title": title,
                    "page_end": section.last_page or section.page,
                    "source_document": "study_guide",
                },
                page=section.page,
            ))
        return out


@dataclass
class _Cell:
    """A table cell's text, horizontal extent and page."""
    text: str
    x0: float
    x1: float
    page: int

    @property
    def mid(self) -> float:
        """Horizontal centre of the cell."""
        return (self.x0 + self.x1) / 2


def _render_table(rows, doc: _Tagged) -> list[str]:
    """
    A prose table as text lines.

    A plain grid (every row the same width: the academic calendar, the
    postgraduate programmes) is one "a | b | c" line per row.

    A table with merged header cells -- the course-declaration rules on
    pp. 23-24, "Εξάμηνο σπουδών" spanning "1ο - 4ο | 5ο, 6ο | 7ο και μετά"
    -- has no span attributes in its tags, and flattened row by row it loses
    which number is which semester's ("Απεριόριστος | 64 | 79"). There each
    header cell labels the data columns printed beneath it, and each value is
    written with its labels: "Εξάμηνο σπουδών 5ο, 6ο: 64". A row that spilled
    over a page break continues the row above it.
    """
    table: list[list[_Cell]] = []
    for row in rows:
        cells = []
        for node in row:
            chars = doc.node_chars(node)
            text = _flat(doc.text(chars=chars)) if chars else ""
            if chars and text:
                cells.append(_Cell(text, min(c["x0"] for c in chars),
                                   max(c["x1"] for c in chars),
                                   min(c["page_number"] for c in chars)))
        if cells:
            table.append(cells)
    if not table:
        return []

    widths = {len(r) for r in table}
    if len(widths) == 1:
        out = []
        for cells in table:
            values: list[str] = []
            for cell in cells:
                if not values or values[-1] != cell.text:
                    values.append(cell.text)
            out.append(" | ".join(values))
        return out

    grid_index = max(range(len(table)), key=lambda i: len(table[i]))
    grid = table[grid_index]
    centres = [c.mid for c in grid]

    def owner(cells: list[_Cell], x: float) -> _Cell | None:
        """The cell of a narrower row whose territory contains x."""
        ordered = sorted(cells, key=lambda c: c.mid)
        for i, cell in enumerate(ordered):
            low = (ordered[i - 1].mid + cell.mid) / 2 if i else cell.x0 - 20
            high = (cell.mid + ordered[i + 1].mid) / 2 if i + 1 < len(ordered) \
                else cell.x1 + 20
            if low <= x < high:
                return cell
        return None

    labels = [[] for _ in grid]
    for header in table[:grid_index]:
        for j, x in enumerate(centres):
            cell = owner(header, x)
            if cell is not None:
                labels[j].append(cell.text)

    records: list[list[str]] = []
    for cells in table[grid_index:]:
        values = [""] * len(grid)
        for cell in cells:
            j = min(range(len(grid)), key=lambda k: abs(centres[k] - cell.mid))
            values[j] = _flat(f"{values[j]} {cell.text}")
        continues = records and len(cells) < len(grid) and cells[0].text[:1].islower()
        if continues:
            records[-1] = [_flat(f"{a} {b}") for a, b in zip(records[-1], values)]
        else:
            records.append(values)

    out = []
    for values in records:
        parts = []
        for label, value in zip(labels, values):
            if not value:
                continue
            name = " ".join(label)
            parts.append(f"{name}: {value}" if name else value)
        out.append("; ".join(parts))
    return out


def _is_bold_line(block: Block) -> bool:
    """
    True if a block is a short bold paragraph without ending punctuation, i.e. an unmarked sub-heading.
    """
    text = block.flat
    return (block.type == "P" and block.bold and 0 < len(text) <= _SUBHEAD_MAX
            and not text.endswith((".", ":", ";", ",")))


def _subheadings(blocks: list[Block]) -> set[int]:
    """
    Indices of the bold paragraphs that are headings Word styled as text.

    A run of consecutive bold lines on one page contributes at most one: its
    first line, and only if body text follows the run. Otherwise the lines
    are content -- the preface's signature ("Πάτρα, Σεπτέμβριος 2026" /
    "Χαράλαμπος Μπεχλιούλης, Καθηγητής" / "Πρόεδρος του Τμήματος ...") --
    and read as headings they became sections with no body, and were lost.
    "Πρόεδροι του Τμήματος μετά την εφαρμογή του Ν. 1268/82" over its
    column line "Χρονική περίοδος Πρόεδρος" is a heading; the column line is
    not.
    """
    visible = [i for i, b in enumerate(blocks) if b.flat]
    out: set[int] = set()
    k = 0
    while k < len(visible):
        i = visible[k]
        if not _is_bold_line(blocks[i]):
            k += 1
            continue
        end = k
        while end + 1 < len(visible) and _is_bold_line(blocks[visible[end + 1]]) \
                and blocks[visible[end + 1]].page == blocks[i].page:
            end += 1
        nxt = blocks[visible[end + 1]] if end + 1 < len(visible) else None
        if nxt is not None and nxt.type in ("P", "L", "Table") \
                and not _is_bold_line(nxt) and not nxt.type.startswith("H"):
            out.add(i)
        k = end + 1
    return out


def _join_list_lines(text: str) -> list[str]:
    """A list's printed lines, with items that wrapped joined back up."""
    out: list[str] = []
    for line in (_flat(x) for x in text.split("\n")):
        if not line:
            continue
        if out and not _BULLET.match(line):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return out


# ---------------------------------------------------------------------------
# curriculum
# ---------------------------------------------------------------------------

_SEMESTER = re.compile(r"^(\d{1,2})\s*Ο\s*ΕΞΑΜΗΝΟ$")
_TRACK = re.compile(r"^ΚΑΤΕΥΘΥΝΣΗ\b")
_GROUP = re.compile(r"^(ΟΜΑΔΑ\s+[Α-Ω])\b")
_SPECIAL = re.compile(r"^(ΔΙΠΛΩΜΑΤΙΚΗ ΕΡΓΑΣΙΑ|ΠΡΑΚΤΙΚΗ ΑΣΚΗΣΗ)$")
_LANGUAGES = re.compile(r"^ΕΠΙΛΟΓΗ ΕΝΟΣ ΑΠΟ ΤΑ ΜΑΘΗΜΑΤΑ")
_TOTALS = re.compile(r"ΣΥΝΟΛΙΚΕΣ.*?(\d{1,2})\s*ΟΥ\s*ΕΞΑΜΗΝΟΥ")
_CHOICE_NOTE = re.compile(r"ΚΑΤ\W{0,2}\s*ΕΠΙΛΟΓΗΝ|ΕΝΑ ΑΠΟ ΤΑ ΜΑΘΗΜΑΤΑ\s*\(")
_OPTION = re.compile(r"^\(?(\d)[.)]\s+")
_LAB = re.compile(r"^Εργ\s*\.?\s*/\s*Φρ\s*\.?", re.I)


@dataclass
class _Course:
    """
    One course of the curriculum tables: code, title, hours, ECTS, semester, track, teachers, ...
    """
    code: str
    printed: str
    page: int | None
    title: str = ""
    hours: str = ""
    breakdown: str = ""
    ects: str = ""
    credit_units: str = ""
    teachers: str = ""
    lab_teachers: str = ""
    semester: int | None = None
    track: str = ""
    group: str = ""
    option: int = 0
    alternatives: str = ""
    in_lab: bool = False


class _Curriculum:
    """
    The programme tables (pp. 33-63).

    State the tables carry in banner rows or captions rather than in columns:
    κατεύθυνση ("ΚΑΤΕΥΘΥΝΣΗ ΕΠΙΚΟΙΝΩΝΙΕΣ"), semester ("7Ο ΕΞΑΜΗΝΟ" -- a row in
    the κατευθύνσεις tables, a caption paragraph above the core ones), and
    group ("ΟΜΑΔΑ Α", "ΔΙΠΛΩΜΑΤΙΚΗ ΕΡΓΑΣΙΑ", the language elective).
    """

    def __init__(self, doc: _Tagged, codes: _Codes):
        """Start with no courses, no current semester and no current track."""
        self.doc = doc
        self.codes = codes
        self.courses: list[_Course] = []
        self.track = ""
        self.semester: int | None = None
        self.group = ""
        self.columns: list[str] | None = None
        self.last: _Course | None = None

    # -- state ---------------------------------------------------------------

    def caption(self, block: Block) -> bool:
        """If the block is a semester caption, switch to that semester and return True."""
        m = _SEMESTER.match(_gfold(block.flat))
        if m:
            self._semester(int(m.group(1)))
            return True
        return False

    def _semester(self, semester: int) -> None:
        """Switch to a new semester and reset the current group."""
        self.semester, self.group, self.last = semester, "", None

    def _banner(self, text: str) -> bool:
        """A one-cell row. True if it was state."""
        flat = _flat(text)
        folded = _gfold(flat)
        if _TRACK.match(folded):
            # "KAΤΕΥΘΥΝΣΗ" is printed with a Latin K and A on p.60.
            self.track = flat.split(None, 1)[1] if " " in flat else ""
            self.semester, self.group, self.last = None, "", None
            return True
        m = _SEMESTER.match(folded)
        if m:
            self._semester(int(m.group(1)))
            return True
        m = _GROUP.match(folded)
        if m:
            self.group, self.last = flat[:len(m.group(1))], None
            return True
        if _SPECIAL.match(folded) or _LANGUAGES.match(folded):
            self.group, self.last = flat, None
            return True
        return False

    # -- tables --------------------------------------------------------------

    def table(self, rows: list[list[dict]]) -> None:
        """
        Read one curriculum table: course rows, continuation rows and group/track headings.
        """
        for cells in rows:
            texts = [self.doc.text(c) for c in cells]
            joined = _gfold(" ".join(_flat(t) for t in texts))
            non_empty = [t for t in texts if _flat(t)]
            if not non_empty:
                continue

            if "ΚΩΔΙΚΟΣ" in joined and "ΤΙΤΛΟΣ" in joined:
                self.columns = [_column_role(t) for t in texts]
                self.last = None
                continue

            totals = _TOTALS.search(joined)
            if totals:
                self._confirm_semester(int(totals.group(1)))
                self.last = None
                continue

            found = self.codes.find(texts[0])
            if found and self.columns:
                self._course_row(cells, texts, found)
                continue

            if len(non_empty) == 1 and self._banner(non_empty[0]):
                continue
            if _CHOICE_NOTE.search(joined):
                continue

            # A row with no code is the rest of the course above it, carried
            # over a page break: "Κουρέτας (ΕΔΙΠ) / Σιντόρης (ΕΔΙΠ) / ..." at
            # the top of p.34 is ECE_Y215's lab staff.
            if self.last is not None and self.columns:
                self._continue(texts)
            else:
                log.debug("curriculum row not understood: %r", joined[:80])

    def _confirm_semester(self, semester: int) -> None:
        """The totals row names the semester the rows above it belong to."""
        for course in reversed(self.courses):
            if course.track or course.semester not in (None, semester):
                break
            course.semester = semester

    def _course_row(self, cells, texts, found) -> None:
        """
        Add the course(s) in a row; a row holding alternative courses ('ή') adds each one.
        """
        if len(found) == 1:
            self._add(found[0], self._values(texts), self.doc.page_of(cells[0]))
            return

        # "ECE_Υ216 / ή / ECE_Υ217": two alternative courses packed into one
        # row, every cell stacking option 1 over option 2. Each cell's
        # characters are split at the height where each code is printed, so
        # "3 / 3" and "4 / 3/4" and the two lecturer lists come apart.
        code_chars = self.doc.node_chars(cells[0])
        line_tops = sorted({round(c["top"], 1) for c in code_chars})
        tops: list[float] = []
        for _, printed in found:
            digits = re.search(r"\d+$", printed).group(0)
            for top in line_tops:
                line = "".join(c["text"] for c in code_chars
                               if abs(c["top"] - top) < 2)
                if digits in line and "ECE" in line and top not in tops:
                    tops.append(top)
                    break
        if len(tops) != len(found):
            log.warning("could not split packed row %s; kept the first code",
                        [p for _, p in found])
            self._add(found[0], self._values(texts), self.doc.page_of(cells[0]))
            return
        edges = [-1.0] + [t - 3 for t in tops[1:]] + [1e9]
        for index, code in enumerate(found):
            values = {}
            for i, role in enumerate(self.columns):
                if i >= len(cells):
                    continue
                chars = [c for c in self.doc.node_chars(cells[i])
                         if edges[index] <= c["top"] < edges[index + 1]]
                values[role] = self.doc.text(chars=chars) if chars else ""
            self._add(code, values, self.doc.page_of(cells[0]))

    def _values(self, texts: list[str]) -> dict:
        """
        A row's cells by column role.

        By position when the row has as many cells as the header. A shorter
        row has had cells merged away -- the thesis row "ECE_ΚΔΕ1030 |
        Διπλωματική Εργασία | 30 |" has no hours cell -- so its numbers are
        matched to the numeric columns from the right (the credit column is
        always last) and any remaining text is the assignment.
        """
        if len(texts) >= len(self.columns):
            return {role: texts[i] for i, role in enumerate(self.columns)}
        values = {"code": texts[0]}
        if len(texts) > 1:
            values["title"] = texts[1]
        numeric_roles = [r for r in self.columns
                         if r in ("Δ", "Φ", "Ε", "hours", "ects", "ects_dm")]
        numbers, words = [], []
        for text in texts[2:]:
            flat = _flat(text)
            if not flat:
                continue
            (numbers if re.fullmatch(r"[\d/+ ]+", flat) else words).append(text)
        for role, text in zip(reversed(numeric_roles), reversed(numbers)):
            values[role] = text
        if words:
            values["teachers"] = "\n".join(words)
        return values

    def _add(self, code, values: dict, page) -> None:
        """
        Create a course from a row's values (title without choice notes) under the current semester and track.
        """
        canonical, printed = code
        title_lines = [line for line in values.get("title", "").split("\n")
                       if line.strip() and not _CHOICE_NOTE.search(_gfold(line))]
        title = _flat("\n".join(title_lines))
        course = _Course(code=canonical, printed=printed, page=page,
                         semester=self.semester, track=self.track,
                         group=self.group)
        option = _OPTION.match(title)
        if option:
            course.option = int(option.group(1))
            title = title[option.end():]
        course.title = title

        # Hours: one column ("3+2") or three (Δ / Φ / Ε).
        course.hours = _flat(values.get("hours", ""))
        parts = [_flat(values.get(k, "")) for k in ("Δ", "Φ", "Ε")]
        if all(p.isdigit() for p in parts):
            course.hours = str(sum(int(p) for p in parts))
            course.breakdown = f"Δ{parts[0]} Φ{parts[1]} Ε{parts[2]}"

        # Credits: "ECTS", or "ΔΜ / ECTS" printed as "4/5" (4 ΔΜ, 5 ECTS).
        if "ects_dm" in values:
            raw = _flat(values["ects_dm"]).replace(" ", "")
            if "/" in raw:
                course.credit_units, _, course.ects = raw.partition("/")
            else:
                course.credit_units = course.ects = raw
        else:
            course.ects = _flat(values.get("ects", "")).replace(" ", "")

        self._staff(course, values.get("teachers", ""))
        self.courses.append(course)
        self.last = course

    def _staff(self, course: _Course, cell: str) -> None:
        """Lecturers, then "Εργ./Φρ." and the lab/tutorial staff."""
        for line in (cell or "").split("\n"):
            line = line.strip()
            if not line:
                continue
            if _LAB.match(line):
                course.in_lab = True
                line = _LAB.sub("", line, count=1).strip()
                if not line:
                    continue
            if course.in_lab:
                course.lab_teachers = _join_names(course.lab_teachers, line)
            else:
                course.teachers = _join_names(course.teachers, line)

    def _continue(self, texts) -> None:
        """Merge a continuation row (e.g. more teachers) into the previous course."""
        filled = [t for t in texts if _flat(t)]
        if len(filled) == 1 and len(texts) < len(self.columns):
            values = {"teachers": filled[0]}
        else:
            values = self._values(texts)
        if _flat(values.get("title", "")):
            self.last.title = _flat(f"{self.last.title} {values['title']}")
        self._staff(self.last, values.get("teachers", ""))

    # -- output --------------------------------------------------------------

    def records(self) -> list[Record]:
        """One 'curriculum_row' Record per course, with alternatives linked."""
        _link_alternatives(self.courses)
        out = []
        for course in self.courses:
            metadata = {
                "kind": "curriculum_row",
                "course_code": course.code,
                "course_code_printed": course.printed,
                "course": course.title,
                "course_title": course.title,
                "ects": course.ects,
                "hours": course.hours,
                "teachers": course.teachers,
                # `type` rather than `kind`: the ECE_UPATRAS sibling rule
                # groups on course_code `when {"type": "course_description"}`.
                "type": "course_description",
                "source_document": "study_guide",
            }
            optional = {
                "credit_units": course.credit_units,
                "hours_breakdown": course.breakdown,
                "lab_teachers": course.lab_teachers,
                "semester": course.semester,
                "track": course.track,
                "group": course.group,
                "alternatives": course.alternatives,
            }
            metadata.update({k: v for k, v in optional.items() if v})
            if course.alternatives:
                metadata["compulsory_elective"] = "ναι"
            out.append(Record(kind="curriculum_row", text=_render_course(course),
                              metadata=metadata, page=course.page))
        return out


def _column_role(header: str) -> str:
    """
    Role of a curriculum column from its header: 'code', 'title', 'hours',
    'ects_dm', 'ects', 'teachers', or the folded header itself.
    """
    folded = _gfold(_flat(header))
    if folded.startswith("ΚΩΔΙΚΟΣ"):
        return "code"
    if folded.startswith("ΤΙΤΛΟΣ"):
        return "title"
    if folded.startswith("ΩΡΕΣ"):
        return "hours"
    if folded.startswith("ΔΜ"):
        return "ects_dm"
    if "ΕCΤS" in folded or "ECTS" in folded:
        return "ects"
    if folded.startswith("ΑΝΑΘΕΣ"):
        return "teachers"
    if folded in ("Δ", "Ε"):
        return folded
    if folded in ("Φ", "Α"):        # the 5th-semester table prints Α for Φ
        return "Φ"
    return f"col:{folded}"


def _join_names(existing: str, line: str) -> str:
    """
    Add one printed line of an assignment cell. A comma only after a finished
    entry: "Καραβατσέλου (ΕΔΙΠ)" then "Σιντόρης (ΕΔΙΠ)" are two people, while
    "Μέλος ΔΕΠ άλλου" then "Τμήματος ή Εντεταλμένος" is one phrase wrapped.
    """
    if not existing:
        return line
    if existing.endswith(")") and not line.startswith("("):
        return f"{existing}, {line}"
    return f"{existing} {line}"


def _link_alternatives(courses: list[_Course]) -> None:
    """Options "1." and "2." of one semester are one compulsory choice."""
    groups: dict = defaultdict(list)
    for course in courses:
        if course.option:
            groups[(course.track, course.semester)].append(course)
    for group in groups.values():
        if len(group) < 2:
            continue
        codes = [c.code for c in group]
        for course in group:
            course.alternatives = " ή ".join(c for c in codes if c != course.code)
            course.group = course.group or "Κατ' επιλογήν υποχρεωτικό"


def _render_course(c: _Course) -> str:
    """
    Greek text summary of a course: code, title, semester/track, hours, ECTS, teachers.
    """
    bits = [f"{c.code} {c.title}."]
    if c.semester:
        where = f"{c.semester}ο εξάμηνο"
        where += f", κατεύθυνση {c.track}" if c.track else ", κορμός"
        bits.append(f"Εξάμηνο: {where}.")
    if c.group:
        bits.append(f"Ομάδα: {c.group}.")
    if c.ects:
        bits.append(f"ECTS: {c.ects}.")
    if c.credit_units:
        bits.append(f"Διδακτικές μονάδες: {c.credit_units}.")
    if c.hours:
        extra = f" ({c.breakdown})" if c.breakdown else ""
        bits.append(f"Ώρες διδασκαλίας: {c.hours}{extra}.")
    if c.teachers:
        bits.append(f"Ανάθεση: {c.teachers.rstrip('.')}.")
    if c.lab_teachers:
        bits.append(f"Εργαστήριο/Φροντιστήριο: {c.lab_teachers.rstrip('.')}.")
    if c.alternatives:
        bits.append("Κατ' επιλογήν υποχρεωτικό: επιλέγεται ένα από "
                    f"{c.code} ή {c.alternatives}.")
    return " ".join(bits)


# ---------------------------------------------------------------------------
# sectors (Τομείς)
# ---------------------------------------------------------------------------

_SECTOR_HEAD = re.compile(r"^ΤΟΜΕΑΣ\s+(.+?)\s*\(([^)]+)\)\s*$")
_ROSTER = re.compile(
    r"^(?P<label>Διευθυντ[ήη]ς|Μέλη\s+Δ\.?\s*Ε\.?\s*Π\.?|Μέλη\s+Ε\.?\s*ΔΙ\.?\s*Π\.?"
    r"|Μέλη\s+Ε\.?\s*Τ\.?\s*Ε\.?\s*Π\.?)\s*:\s*(?P<value>.*)$")
_LAB_HEAD = re.compile(r"^(\d+)\.\s*((?:ΕΡΓΑΣΤΗΡΙΟ|ΣΠΟΥΔΑΣΤΗΡΙΟ)\b.*)$")
_LABS = re.compile(r"^ΕΡΓΑΣΤΗΡΙΑ\s*:?\s*$")
_DIRECTOR = re.compile(r"^Διευθυντ[ήη]ς\s*:\s*(.*)$")
_PERSON = re.compile(r"^[Α-ΩΆ-Ώ][α-ωά-ώϊϋΐΰ]+(?:\s+[Α-ΩΆ-Ώ][α-ωά-ώϊϋΐΰ.]+){1,2}$")
_CATEGORY = {"ΔΕΠ": "dep", "ΕΔΙΠ": "edip", "ΕΤΕΠ": "etep"}
_CATEGORY_LABEL = {"dep": "Μέλη Δ.Ε.Π.", "edip": "Μέλη Ε.ΔΙ.Π.",
                   "etep": "Μέλη Ε.Τ.Ε.Π."}


@dataclass
class _Lab:
    """
    A laboratory of a sector.

    Attributes:
        number / title: As printed.
        director:       Director's name, if any.
        status:         How the director was given: 'stated', 'vacant' ('-'),
                        'unlabelled' or 'absent'.
    """
    number: int
    title: str
    director: str = ""
    status: str = "absent"      # stated | vacant ("-") | unlabelled | absent


@dataclass
class _Sector:
    """
    A sector (τομέας): title, abbreviation, description, director, labs and members by category.
    """
    title: str
    abbr: str
    page: int | None
    description: list[str] = field(default_factory=list)
    director: str = ""
    members: dict = field(default_factory=lambda: {"dep": [], "edip": [],
                                                   "etep": []})
    labs: list[_Lab] = field(default_factory=list)
    mode: str = "description"
    category: str | None = None


class _Sectors:
    """The four Τομείς. The tag tree has one P per printed roster line."""

    def __init__(self):
        """Start with no sectors."""
        self.sectors: list[_Sector] = []

    def block(self, block: Block) -> bool:
        """Consume a block of the Τομείς chapter. False = ordinary prose."""
        m = _SECTOR_HEAD.match(block.flat)
        if m:
            self.sectors.append(_Sector(title=block.flat, abbr=m.group(2),
                                        page=block.page))
            return True
        if not self.sectors:
            return False                # the chapter's introduction
        for line in block.text.split("\n"):
            line = _flat(line)
            if line:
                self._line(self.sectors[-1], line)
        return True

    def _line(self, s: _Sector, line: str) -> None:
        """
        Read one line of a sector's text: description, director, lab list or member roster.
        """
        roster = _ROSTER.match(line)
        lab_head = _LAB_HEAD.match(re.sub(r"^[•\s]+", "", line))
        if lab_head or _LABS.match(line):
            s.mode = "labs"
            if lab_head:
                s.labs.append(_Lab(int(lab_head.group(1)), lab_head.group(2)))
            return
        if s.mode == "labs" and s.labs:
            lab = s.labs[-1]
            director = _DIRECTOR.match(line)
            if director:
                value = director.group(1).strip()
                lab.director = "" if value in {"-", "–", "—"} else value
                lab.status = "stated" if lab.director else "vacant"
            elif _PERSON.match(line) and lab.status == "absent":
                lab.director, lab.status = line, "unlabelled"
            elif line == line.upper():
                # A wrapped lab title: "... (VLSI-" / "DESIGN)".
                joiner = "" if lab.title.endswith("-") else " "
                lab.title = f"{lab.title}{joiner}{line}"
            return
        if roster:
            s.mode = "roster"
            value = roster.group("value").strip()
            if _fold(roster.group("label")).startswith("ΔΙΕΥΘΥΝΤ"):
                s.director, s.category = value, None
            else:
                key = re.sub(r"[^Α-Ω]", "",
                             _fold(roster.group("label")).replace("ΜΕΛΗ", ""))
                s.category = _CATEGORY.get(key)
                if s.category and value:
                    s.members[s.category].append(value)
            return
        if s.mode == "roster" and s.category and _PERSON.match(line):
            s.members[s.category].append(line)
            return
        s.description.append(line)

    def records(self) -> list[Record]:
        """One 'guide_section' Record per sector."""
        _normalise_name_order(self.sectors)
        return [Record(kind="guide_section", text=_render_sector(s),
                       metadata=_sector_metadata(s), page=s.page)
                for s in self.sectors]


def _normalise_name_order(sectors: list[_Sector]) -> None:
    """Lab directors are printed "Μιχαήλ Μπίρμπας", rosters "Μπίρμπας Μιχαήλ"."""
    known = {_fold(n): n for s in sectors for group in s.members.values()
             for n in group}

    def fix(name: str) -> str:
        """
        Rewrite a two-word name to the 'known' order if only its reversed form is known.
        """
        parts = name.split()
        if len(parts) == 2 and _fold(name) not in known:
            return known.get(_fold(f"{parts[1]} {parts[0]}"), name)
        return name

    for s in sectors:
        s.director = fix(s.director)
        for lab in s.labs:
            lab.director = fix(lab.director)


_LAB_STATUS = {"vacant": "δεν έχει οριστεί (στον οδηγό: «-»)",
               "absent": "δεν αναφέρεται στον οδηγό"}


def _render_sector(s: _Sector) -> str:
    """Greek text of a sector: title, description, director, labs and members."""
    out = [s.title]
    if s.description:
        out.append(" ".join(s.description))
    out.append(f"Διευθυντής Τομέα: {s.director or 'δεν αναφέρεται στον οδηγό'}.")
    for key in ("dep", "edip", "etep"):
        if s.members[key]:
            out.append(f"{_CATEGORY_LABEL[key]} ({len(s.members[key])}): "
                       + ", ".join(s.members[key]) + ".")
    if s.labs:
        out.append(f"Εργαστήρια του Τομέα ({len(s.labs)}):")
        for lab in s.labs:
            who = lab.director or _LAB_STATUS[lab.status]
            out.append(f"{lab.number}. {lab.title} — Διευθυντής: {who}.")
    return "\n".join(out)


def _sector_metadata(s: _Sector) -> dict:
    """Flat (string-only) metadata of a sector Record."""
    # Flat strings: list values are not portable across vector stores.
    return {
        "kind": "guide_section",
        "section": f"Ακαδημαϊκή δομή και διάρθρωση > Τομείς > {s.title}",
        "title": s.title,
        "sector": s.title,
        "sector_abbr": s.abbr,
        "sector_director": s.director,
        "members_dep": "; ".join(s.members["dep"]),
        "members_edip": "; ".join(s.members["edip"]),
        "members_etep": "; ".join(s.members["etep"]),
        "labs": "; ".join(f"{lab.title} = {lab.director or '-'}"
                          for lab in s.labs),
        "source_document": "study_guide",
    }


# ---------------------------------------------------------------------------
# syllabi
# ---------------------------------------------------------------------------

# "ECE_AK701, Θεωρία Πληροφορίας" -- a bold paragraph opening each entry.
_SYLLABUS_HEAD = re.compile(
    r"^\s*ECE\s*_\s*[A-Za-zΑ-Ωα-ω]{1,4}\s*\d{2,4}\s*[,.\-–]\s*(.+)$")


@dataclass
class _Syllabus:
    """One course's syllabus section: code, heading, title, page and text lines."""
    code: str
    printed: str
    heading: str
    title: str
    page: int | None
    lines: list[str] = field(default_factory=list)


class _Syllabi:
    """Collects the per-course syllabus sections."""
    def __init__(self, codes: _Codes):
        """Start with no open syllabus."""
        self.codes = codes
        self.current: _Syllabus | None = None
        self.done: list[_Syllabus] = []

    def block(self, block: Block) -> None:
        """
        Start a new syllabus at a course heading, or add the block's text to the current one.
        """
        text = block.flat
        if not text:
            return
        # One heading is printed as a bulleted list item ("• ECE_ΓΚ708,
        # ΦΩΤΟΗΛΕΚΤΡΟΝΙΚΕΣ ΔΙΑΤΑΞΕΙΣ", p.80); read as body text, that course
        # vanished into the syllabus before it.
        bare = re.sub(r"^[•▪●○■\-–\s]+", "", text)
        head = _SYLLABUS_HEAD.match(bare)
        found = self.codes.find(bare[:40])
        one_line = "\n" not in block.text.strip()
        if head and found and len(bare) < 200 and (
                (block.type == "P" and (block.bold or one_line))
                or (block.type == "L" and one_line)):
            # (Headings wrap: "ECE_Y210, ΕΙΣΑΓΩΓΗ ΣΤΗΝ ΕΠΙΣΤΗΜΗ ... ΚΑΙ
            # ΤΕΧΝΟΛΟΓΙΑΣ / ΥΠΟΛΟΓΙΣΤΩΝ" is one bold paragraph on two lines.)
            text = bare
            self.flush()
            code, printed = found[0]
            self.current = _Syllabus(code=code, printed=printed, heading=text,
                                     title=_flat(head.group(1)), page=block.page)
            return
        if self.current is None:
            return
        if block.type == "L":
            text = "\n".join(_join_list_lines(block.text))
        self.current.lines.append(text)

    def flush(self) -> None:
        """Close the current syllabus if it has text."""
        if self.current is not None and self.current.lines:
            self.done.append(self.current)
        self.current = None

    def records(self, curriculum: list[Record]) -> list[Record]:
        """
        One record per syllabus, joined to the curriculum by course_code: the
        title as the curriculum prints it (the syllabus heading is often in
        capitals) and every semester / κατεύθυνση the course is offered in.
        """
        rows: dict = defaultdict(list)
        for record in curriculum:
            rows[record.metadata["course_code"]].append(record.metadata)
        out = []
        for s in self.done:
            matched = rows.get(s.code, [])
            title = matched[0]["course_title"] if matched else s.title
            offered = sorted({
                f"{r['semester']}ο εξάμηνο ({r.get('track') or 'κορμός'})"
                for r in matched if r.get("semester")})
            metadata = {
                "kind": "course_syllabus",
                "course_code": s.code,
                "course_code_printed": s.printed,
                "course": title,
                "course_title": title,
                "title": s.heading,
                "section": f"Περιεχόμενο Μαθημάτων > {s.heading}",
                "type": "course_description",
                "source_document": "study_guide",
            }
            semesters = sorted({r["semester"] for r in matched if r.get("semester")})
            if semesters:
                metadata["semesters"] = ", ".join(str(x) for x in semesters)
            if offered:
                metadata["offered_in"] = "; ".join(offered)
            out.append(Record(kind="course_syllabus",
                              text=f"{s.code} {title}\n" + "\n".join(s.lines),
                              metadata=metadata, page=s.page))
        return out


# ---------------------------------------------------------------------------
# staff
# ---------------------------------------------------------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
_RANKS = (("ΑΝΑΠΛΗΡΩΤ", "Αναπληρωτής Καθηγητής"),
          ("ΕΠΙΚΟΥΡ", "Επίκουρος Καθηγητής"),
          ("ΚΑΘΗ", "Καθηγητής"))        # also catches "Καθητής" (sic, p.10)


@dataclass
class _Person:
    """A staff member: name, page, category, position (with its phone and email),
    personal phone and email, rank, degrees, research interests and roles."""
    name: str
    page: int | None = None
    category: str = ""
    position: str = ""
    position_telephone: str = ""
    position_email: str = ""
    telephone: str = ""
    email: str = ""
    rank: str = ""
    degrees: str = ""
    research: str = ""
    roles: list[str] = field(default_factory=list)
    variants: list[str] = field(default_factory=list)


class _Staff:
    """Collects staff contacts from the guide's tables and profiles."""
    def __init__(self, doc: _Tagged):
        """Start with no people."""
        self.doc = doc
        self.people: dict[str, _Person] = {}
        self._profile: _Person | None = None

    def _get(self, name: str) -> _Person:
        """The person with this name (accent-insensitive), created if new."""
        key = _fold(name)
        if key not in self.people:
            self.people[key] = _Person(name=name)
        return self.people[key]

    def profile_block(self, block: Block) -> None:
        """ "• Name, Rank" / degrees / research area in bold (pp. 8-10)."""
        text = block.flat
        if not text:
            return
        if block.type == "L":
            m = re.match(r"^[•▪●\-\s]*([^,]+),\s*(.+)$", text)
            if m:
                person = self._get(m.group(1).strip())
                folded = _fold(m.group(2))
                person.rank = next((r for k, r in _RANKS if k in folded),
                                   m.group(2).strip())
                person.category = person.category or "Μέλη Δ.Ε.Π."
                person.page = person.page or block.page
                self._profile = person
            return
        if self._profile is None:
            return
        if block.bold:
            self._profile.research = _flat(f"{self._profile.research} {text}")
        else:
            self._profile.degrees = _flat(f"{self._profile.degrees} {text}")

    def contact_table(self, rows) -> None:
        """Read a staff contact table, tracking the category rows between people."""
        category = ""
        for cells in rows:
            texts = [_flat(self.doc.text(c)) for c in cells]
            if not any(texts) or _fold(texts[0]).startswith("ΟΝΟΜΑΤΕΠΩΝΥΜΟ"):
                continue
            if len([t for t in texts if t]) == 1 and not _EMAIL.search(texts[0]):
                category = texts[0]          # "Μέλη Δ.Ε.Π.", "Διοικητικό ..."
                continue
            name, position = texts[0], ""
            m = re.match(r"^([^()]+?)\s*\(([^)]+)\)\s*$", name)
            if m:                            # "Πρόεδρος (Μπεχλιούλης Χαράλαμπος)"
                position, name = m.group(1).strip(), m.group(2).strip()
            person = self._get(name)
            person.page = person.page or self.doc.page_of(cells[0])
            phone = texts[1] if len(texts) > 1 else ""
            email = texts[2] if len(texts) > 2 else ""
            if not _EMAIL.search(email):
                hit = _EMAIL.search(" ".join(texts))
                email = hit.group(0) if hit else ""
            if position:
                # "Γραμματέας (Ντότσικα Ζωή) | 2610 996 492 |
                # ecesecr@upatras.gr": the office's contact, kept as such.
                # The person's own row, if there is one, supplies theirs.
                person.position = position
                person.position_telephone, person.position_email = phone, email
            else:
                person.category = category or person.category
                person.telephone = phone or person.telephone
                person.email = email or person.email

    def add_sector_roles(self, sectors: list[_Sector]) -> None:
        """Add sector director / lab director / member roles to the people they name."""
        for s in sectors:
            if s.director:
                self._role(s.director, f"Διευθυντής Τομέα {s.abbr}")
            for names in s.members.values():
                for name in names:
                    self._role(name, f"Μέλος Τομέα {s.abbr}")
            for lab in s.labs:
                if lab.director:
                    self._role(lab.director, f"Διευθυντής: {lab.title}")

    def _role(self, name: str, role: str) -> None:
        """Add a role to a known person once."""
        person = self.people.get(_fold(name))
        if person is not None and role not in person.roles:
            person.roles.append(role)

    def _merge_variants(self) -> None:
        """
        One person under two spellings of the first name.

        The Δ.Ε.Π. list and the contact table disagree on three names:
        "Δενάζης Σπύρος" / "Δενάζης Σπυρίδων", "Καμπίτσης Γεώργιος" /
        "Καμπίτσης Γιώργος", "Κωνσταντόπουλος Γεώργιος" / "Κωνσταντόπουλος
        Γιώργος". Kept apart, each is two records -- the profile with no
        phone and the phone with no profile -- and a question about the
        person gets whichever half it retrieves. Merged when the surname is
        one profile and one contact row and nothing else; two people who
        share a surname (Μπίρμπας Αλέξιος, Μπίρμπας Μιχαήλ) are left alone.
        """
        by_surname: dict = defaultdict(list)
        for key, person in self.people.items():
            by_surname[key.split()[0]].append(key)
        for keys in by_surname.values():
            profiles = [k for k in keys if self.people[k].rank]
            contacts = [k for k in keys if not self.people[k].rank]
            if len(keys) != 2 or len(profiles) != 1 or len(contacts) != 1:
                continue
            keep, drop = self.people[profiles[0]], self.people.pop(contacts[0])
            keep.variants.append(drop.name)
            keep.telephone = keep.telephone or drop.telephone
            keep.email = keep.email or drop.email
            keep.position = keep.position or drop.position
            keep.position_telephone = keep.position_telephone or drop.position_telephone
            keep.position_email = keep.position_email or drop.position_email
            keep.category = keep.category or drop.category
            keep.page = min(x for x in (keep.page, drop.page) if x) if (keep.page or drop.page) else None
            log.debug("merged %r into %r", drop.name, keep.name)

    def records(self) -> list[Record]:
        """One 'staff_contact' Record per person, after merging name variants."""
        self._merge_variants()
        out = []
        for p in self.people.values():
            metadata = {
                "kind": "staff_contact",
                "name": p.name,
                "title": p.name,
                # Emitted even when blank: metadata_schema.ABSENCE_SIGNIFICANT
                # turns an empty value into a `fields_empty` note, which stops
                # the model borrowing a neighbour's number.
                "telephone": p.telephone,
                "email": p.email,
                "office": "",
                "contact_hours": "",
                "staff_rank": p.rank or p.position,
                "staff_category": p.category,
                "source_document": "study_guide",
            }
            if not p.telephone and not p.email:
                p.telephone, p.email = p.position_telephone, p.position_email
            extra = {"name_variants": "; ".join(p.variants),
                     "position": p.position,
                     "position_telephone": p.position_telephone,
                     "position_email": p.position_email,
                     "degrees": p.degrees,
                     "research_area": p.research, "roles": "; ".join(p.roles)}
            metadata.update({k: v for k, v in extra.items() if v})

            bits = [f"{p.name}" + (f" (και ως {', '.join(p.variants)})"
                                    if p.variants else "") + "."]

            def said(label, value):
                """Append one ``label: value.`` sentence to the record text."""
                bits.append(f"{label}: {str(value).rstrip(' .')}.")

            if p.position:
                office = ", ".join(x for x in (p.position_telephone,
                                               p.position_email) if x)
                bits.append(f"Θέση: {p.position}"
                            + (f" (επικοινωνία θέσης: {office})" if office else "")
                            + ".")
            if p.rank:
                said("Βαθμίδα", p.rank)
            if p.category:
                said("Κατηγορία", p.category)
            if p.research:
                said("Γνωστικό αντικείμενο", p.research)
            if p.degrees:
                said("Σπουδές", p.degrees)
            if p.roles:
                said("Ρόλοι", "; ".join(p.roles))
            said("Τηλέφωνο", p.telephone or "δεν καταγράφεται")
            said("Email", p.email or "δεν καταγράφεται")
            out.append(Record(kind="staff_contact", text=" ".join(bits),
                              metadata=metadata, page=p.page))
        return out