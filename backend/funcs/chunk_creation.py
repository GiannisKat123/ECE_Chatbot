"""
Splitting extracted document text into chunks for indexing.

Pipeline (``chunk_document`` -> ``chunk_text``):

1. ``extract`` the file to text (see extract_file_contents.py).
2. ``_parse_blocks`` cuts the text into blocks -- headings, prose, tables,
   code, lists -- remembering each block's page/slide/sheet and its section
   path (the stack of headings above it).
3. Blocks are packed into chunks of at most ``max_tokens``, with
   ``overlap_tokens`` of the previous chunk repeated at the start of the next.
   Tables are kept apart from prose; a large table is split by rows with its
   header repeated, and record-like tables become one chunk per row so each
   row's fields are searchable metadata.
4. Chunks below ``min_tokens`` are merged into a neighbour; short repeated
   chunks (headers, footers) are dropped.

Each ``Chunk`` carries metadata (section, page, document title, file name,
...); ``embed_text`` is what is actually embedded. ``chunk_by_chars`` /
``chunk_document_by_chars`` run the same pipeline measuring sizes in
characters (the 'char' strategy).
"""
from __future__ import annotations
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from .extract_file_contents import ExtractionError, extract
from pypdf import PdfReader
import zipfile
from xml.etree import ElementTree as ET
from funcs import table_fields

__all__ = ['Chunk', 'chunk_text', 'chunk_by_chars', 'chunk_document',
           'chunk_document_by_chars', 'split_chars', 'document_metadata',
           'to_jsonl', 'table_extraction_report', 'parse_markdown_table',
           'rows_from_table', 'ExtractionError']

# Metadata keys chunk_text owns. A table column sharing one of these names is
# kept under its own key instead of overwriting the bookkeeping.
_RESERVED_META = {
    'kind', 'n_chars', 'n_tokens', 'hash', 'source', 'pages', 'section',
    'sheet', 'slide', 'part', 'index', 'total', 'id', 'has_overlap',
    'needs_review', 'text', 'table_caption', 'header_recovered',
}

_PAGE_RE = re.compile(r"^\[page (\d+)\]$")
_SLIDE_RE = re.compile(r"^##\s+Slide\s+(\d+)$")
_SHEET_RE = re.compile(r"^##\s+Sheet:\s*(.+)$")
_MD_HEAD_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_TABLE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_FENCE_RE = re.compile(r"^\s*```")
# "3.", "3.1", "IV." - numbered headings in PDFs, which carry no markdown
_NUM_HEAD_RE = re.compile(r"^((?:\d+\.){1,3}\d*|[IVXLC]+\.)\s+\S.{0,70}$")

# A dotted date, or a range of them, at the start of a line.
#
# _NUM_HEAD_RE cannot tell "1.2.3 Εισαγωγή" from "1.9.25 - 31.8.28 Χαράλαμπος
# Μπεχλιούλης": both are dotted numbers followed by a space and text. The
# second is a row of the past-presidents table in the study guide, and because
# a detected heading is CONSUMED -- push_heading() then `continue`, the line is
# never added to any block -- the whole table vanished from the index. 23 rows,
# every head of department since 1984.
#
# That is also the answer to a question the eval asks: "ποιος ήταν πρόεδρος
# πριν από τον Μπεχλιούλη" is the row "1.9.24 - 31.8.25  Αντώνιος Θ.
# Αλεξανδρίδης", which no passage contained.
_DATE_ROW_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{2,4}\s*(?:[-–—]|$)")

# A line that assigns a value to a range or a label. Never a heading.
#
#     5,0 - 6,49 = ΚΑΛΩΣ
#     6,50 - 8, 49 = ΛΙΑΝ ΚΑΛΩΣ
#     8,50 - 10,0 = ΑΡΙΣΤΑ
#
# All three satisfied the all-caps heading test (few words, no lower case, an
# upper-case letter present). The heading branch only fires when no prose block
# is open -- so the first row, which followed "Χαρακτηρισμός Βαθμού Διπλώματος"
# directly, was appended to prose and kept, while the blank line after it closed
# the block and the remaining two were consumed by push_heading() and never
# emitted. The index held the grading scale with two of its three rows missing,
# which is why "με βαθμό 8,60 τι χαρακτηρισμό παίρνω" answered ΛΙΑΝ ΚΑΛΩΣ: the
# ΑΡΙΣΤΑ row did not exist.
#
# A heading does not assign anything, so an "=" is disqualifying on its own.
_ASSIGNMENT_RE = re.compile(r"[=:]\s*\S")
_NUMERIC_ROW_RE = re.compile(r"^[\d.,\s]+[-–—][\d.,\s]+")

# --------------------------------------------------------------------------
# document-level metadata
# --------------------------------------------------------------------------

_OOXML_PROPS = {
    "title": "title", "creator": "author", "subject": "subject",
    "description": "description", "keywords": "keywords",
    "lastModifiedBy": "last_modified_by", "created": "created",
    "modified": "modified", "category": "category",
}

# Authoring tools stamp these in when the user never filled the field. Left
# alone they end up in the embedding header as '[untitled | page 2]', which
# is worse than no header at all.
_PLACEHOLDERS = {"untitled", "unspecified", "anonymous", "unknown", "none",
                 "default", "n/a", "na", "(none)", "no title", "document",
                 "title", "author", "subject", "-"}
_TOOL_TITLE_RE = re.compile(
    r"^(microsoft\s+(word|powerpoint|excel)\s*-\s*|untitled\s*\d*$)", re.I)
_FILENAME_TITLE_RE = re.compile(
    r"^[\w ,()\-]+\.(docx?|pptx?|xlsx?|pdf|tex|pages|odt|rtf)$", re.I)
_PDF_DATE_RE = re.compile(
    r"^D:(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?")

_ABBREV = {"mr", "mrs", "ms", "dr", "prof", "st", "fig", "eq", "no", "vs",
           "etc", "al", "inc", "ltd", "jr", "sr", "e.g", "i.e", "cf", "approx"}
_SENT_RE = re.compile(r"(?<=[.!?])\s+")

CELL_BREAK = "<br>"

_ROW_RE = re.compile(r"^\s*\|(.*)\|\s*$")
_SEP_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

# A cell worth forward-filling is one the source left blank because the value
# above still applies (a vertically merged date). A cell that is blank in the
# header row is just an unnamed column.
_FILLABLE_BLANK = {"", "-", "—"}

# Cells that no column title contains: course codes, dates, emails, bare
# credit counts. One of these in the first row means the row is data that lost
# its header, not a header.
_DATA_CELL_RE = re.compile(
    r"ECE[_\-]?[A-ZΑ-Ω]{0,4}\d{3,4}"
    r"|\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}"
    r"|\S+@\S+\.\S+"
    r"|^\d{1,2}\s*(?:\+\s*\d{1,2})?$",
    re.IGNORECASE,
)

# A banner line is short. Anything longer is a sentence that happens to
# mention a semester, not a heading announcing one.
_BANNER_MAX_CHARS = 40

# Patterns that reliably START a record inside a stacked cell, most specific
# first. See _align_cell: a cell is aligned by counting these rather than
# counting lines, so a title that wrapped onto an extra line does not inflate
# the count and throw the whole row out of alignment.
#
# This tuple is the one domain-specific thing in the module. Swap it for a
# different corpus; the alignment logic underneath is shape-agnostic.
_ANCHOR_RES = (
    re.compile(r"^\d{1,2}\s*[/.\-]\s*\d{1,2}(?:\s*[/.\-]\s*\d{2,4})?\b"),
    re.compile(r"^\d{1,2}[:.]\d{2}\b"),
    re.compile(r"^ECE[_\-]?[A-ZΑ-Ω]{0,4}\d{3,4}", re.IGNORECASE),
    re.compile(r"^\d{1,2}(?:\s*\+\s*\d{1,2})?$"),
    re.compile(r"^[A-ZΑ-Ω][A-ZΑ-Ω0-9/\-]{0,7}$"),
    re.compile(r"^[A-ZΑ-Ω][A-ZΑ-Ωa-zα-ωάέήίόύώϊϋΐΰ]+"),
)

# A line that continues the one above rather than starting a record: opens
# lowercase, opens with punctuation, opens with a connector word, or the line
# above was hyphen-broken.
_CONNECTOR_RE = re.compile(
    r"^(?:και|της|του|των|στο|στη|για|the|of|and|for)\b", re.IGNORECASE)
_OPENS_LOWER_RE = re.compile(r"^[a-zα-ωάέήίόύώϊϋΐΰ(\[]")
_OPENS_PUNCT_RE = re.compile(r"^[-–—&+/,·]")


@dataclass
class Row:
    """
    One row of a parsed table.

    Attributes:
        fields:           Column header -> cell value.
        index:            Row position in the table.
        needs_review:     Set when the row looked malformed.
        header_recovered: Set when the header came from a neighbouring table.
    """
    fields: dict[str, str]
    index: int
    needs_review: bool = False
    header_recovered: bool = False

    def render(self, context: list[str] | None = None) -> str:
        """
        The row as text: optional '[section > path]' line, then one 'header: value' line per non-empty cell.
        """
        head = " > ".join(context) if context else ""
        body = "\n".join(f"{k}: {v}" for k, v in self.fields.items() if v)
        return f"[{head}]\n{body}" if head else body


# --------------------------------------------------------------------------
# table structure
# --------------------------------------------------------------------------

def _looks_like_header(cells: list[str]) -> bool:
    """
    True if a row has at least 2 filled cells and none of them looks like data (dates, numbers, ...).
    """
    filled = [c.strip() for c in cells if c and c.strip()]
    if len(filled) < 2:
        return False
    return not any(_DATA_CELL_RE.search(c) for c in filled)


def _is_header_continuation(row: list[str], following: list[str] | None) -> bool:
    """
    Is `row` the second physical line of a wrapped header?

    Word wraps 'Κωδικός Μαθήματος' onto two lines inside one cell and pdfplumber
    hands back two rows. The tell is not the shape of `row` -- a vertically
    merged column repeats its value, so the continuation can be just as full as
    the header -- but the contrast with what follows it: header text carries no
    course code, no email, no bare count, and the row after a continuation does.
    """
    filled = [c.strip() for c in row if c and c.strip()]
    if not filled or len(filled) > len(row):
        return False
    if any(_DATA_CELL_RE.search(c) for c in filled):
        return False
    if any(len(c) > 60 or len(c.split()) > 3 for c in filled):
        return False
    # Without a data row underneath, `row` is the data and there is nothing to
    # continue into.
    return bool(following) and any(
        _DATA_CELL_RE.search(c.strip()) for c in following if c and c.strip()
    )


def _join_header(head: list[str], cont: list[str]) -> list[str]:
    """Merge a continuation line into the header, dropping repeated cells."""
    out = []
    for a, b in zip(head, cont):
        a, b = (a or "").strip(), (b or "").strip()
        if not b or b == a:
            out.append(a)
        elif not a:
            out.append(b)
        else:
            out.append(f"{a} {b}")
    return out


def parse_markdown_table(
    block: str,
    fallback_header: list[str] | None = None,
) -> tuple[list[str], list[list[str]], list[str]]:
    """
    Return (header, rows, captions).

    Captions are the one-cell banner rows a table carries above its real
    header -- "8Ο ΕΞΑΜΗΝΟ", "ΟΜΑΔΑ Α", "ΚΑΤΕΥΘΥΝΣΗ ΕΠΙΚΟΙΝΩΝΙΕΣ". Taking them
    as the header, which is what reading line 0 unconditionally does, costs
    both the column names and the banner. They are the most reliable statement
    of semester, track and group in the document.

    When the first real row is data rather than titles, the table is a
    continuation across a page break. `fallback_header` -- the header of the
    preceding table of the same width -- restores the columns and keeps the row
    that would otherwise have been eaten.
    """
    lines = [l for l in block.splitlines() if _ROW_RE.match(l)]
    lines = [l for l in lines if not _SEP_RE.match(l)]
    if len(lines) < 2:
        return [], [], []

    def cells(line: str) -> list[str]:
        """Cells of one markdown table line, stripped."""
        return [c.strip() for c in _ROW_RE.match(line).group(1).split("|")]

    rows = [cells(l) for l in lines]
    width = max(len(r) for r in rows)
    rows = [(r + [""] * width)[:width] for r in rows]

    captions: list[str] = []
    while len(rows) > 1 and width > 1:
        filled = [c for c in rows[0] if c.strip()]
        if len(filled) > 1:
            break
        if filled:
            captions.append(filled[0].strip())
        rows.pop(0)

    if len(rows) < 2:
        return [], [], captions

    if _looks_like_header(rows[0]):
        header, body = rows[0], rows[1:]
        # One continuation line only. Three-line headers exist but every line
        # consumed is a data row at risk if the guess is wrong.
        if body and _is_header_continuation(
                body[0], body[1] if len(body) > 1 else None):
            header = _join_header(header, body[0])
            body = body[1:]
        return header, body, captions

    if fallback_header and len(fallback_header) == width:
        return list(fallback_header), rows, captions
    return [f"col{i + 1}" for i in range(width)], rows, captions


def _table_width(block: str) -> int:
    """Number of columns of a markdown table block (widest row, separator lines ignored)."""
    rows = [_ROW_RE.match(l) for l in block.splitlines()]
    widths = [len(m.group(1).split("|")) for m in rows
              if m and not _SEP_RE.match(m.string)]
    return max(widths, default=0)


def _banner_semester(text: str) -> str | None:
    """The last semester-announcing line in a block, or None."""
    found = None
    for line in (text or "").splitlines():
        line = line.strip()
        if (line and len(line) <= _BANNER_MAX_CHARS
                and table_fields.semester_in(line) is not None):
            found = line
    return found


def _semester_candidates(blocks: list[dict]) -> dict[int, str]:
    """
    Every semester banner in the document, keyed by block index.

    The exam schedule prints "ΕΞΑΜΗΝΟ 1ο" in the page header rather than as a
    row inside the grid, so `captions` never sees it. It then reaches blocks by
    one of two routes depending on what surrounds it, and both are collected:

      * as a heading -- "ΕΞΑΜΗΝΟ 1ο" passes _is_heading_line (two words, one
        lowercase omicron), so it goes onto the section stack and appears in no
        block's text at all;
      * as prose, when a neighbouring line stopped the heading test firing.

    Indexed by block position, not by page. The layout engine pulls a page's
    grid out before its header text, so the banner announcing page 3 is
    recorded while the extractor is still nominally on page 2 -- page numbers
    put it on the wrong side of the table it belongs to.
    """
    out: dict[int, str] = {}
    for i, b in enumerate(blocks):
        for heading in reversed(b.get('section') or ()):
            if (len(heading) <= _BANNER_MAX_CHARS
                    and table_fields.semester_in(heading) is not None):
                out[i] = heading
                break
        if i in out or b['kind'] != 'prose':
            continue
        banner = _banner_semester(b['text'])
        if banner:
            out[i] = banner
    return out


def _banner_for(index: int, candidates: dict[int, str],
                window: int = 3) -> str | None:
    """
    The banner nearest a table, preferring one that follows it.

    Following wins ties because the grid is emitted before the header text: a
    page's own "ΕΞΑΜΗΝΟ 7ο" lands at a LATER block index than the table it
    announces, while a banner the same distance behind belongs to the page
    before. The window keeps an unrelated banner further down the document
    from reaching a table that simply has none.
    """
    best, best_key = None, None
    for i, banner in candidates.items():
        distance = abs(i - index)
        if distance > window:
            continue
        key = (distance, 0 if i > index else 1)
        if best_key is None or key < best_key:
            best, best_key = banner, key
    return best


def _forward_fill(rows: list[list[str]]) -> list[list[str]]:
    """
    Carry a value down into the blanks a vertical merge left behind.

    Only leading columns: a blank in the middle of a row is genuinely absent
    (no examiner listed), while a blank first column almost always means "same
    as above". Stopping at the first non-blank cell keeps that distinction.
    """
    out: list[list[str]] = []
    previous: list[str] = []
    for row in rows:
        filled = list(row)
        for i, value in enumerate(filled):
            if value.strip() not in _FILLABLE_BLANK:
                break
            if previous and previous[i].strip():
                filled[i] = previous[i]
        out.append(filled)
        previous = filled
    return out


# --------------------------------------------------------------------------
# stacked rows
# --------------------------------------------------------------------------

def _cell_lines(cell: str) -> list[str]:
    """The lines inside a table cell, split at CELL_BREAK, empty ones dropped."""
    return [p.strip() for p in cell.split(CELL_BREAK) if p.strip()]


def _is_continuation(line: str, previous: str) -> bool:
    """
    True if ``line`` continues ``previous`` (hyphenated break, starts lower-case or with punctuation, or with a connector word).
    """
    if previous.endswith(("-", "‑", "–")):
        return True
    if _OPENS_LOWER_RE.match(line) or _OPENS_PUNCT_RE.match(line):
        return True
    return bool(_CONNECTOR_RE.match(line))


def _fold_continuations(lines: list[str], target: int) -> list[str]:
    """Merge wrapped lines back into their predecessor until `target` remain."""
    out = list(lines)
    while len(out) > target:
        idx = next((i for i in range(1, len(out))
                    if _is_continuation(out[i], out[i - 1])), None)
        if idx is None:
            break
        out[idx - 1] = f"{out[idx - 1]} {out[idx]}"
        out.pop(idx)
    return out


def _anchor_groups(lines: list[str], slots: int) -> list[str] | None:
    """
    Group `lines` into `slots` records by the anchor pattern matching exactly
    `slots` of them. Lines between two anchors belong to the earlier one, which
    is how a wrapped course title stays attached to its own record instead of
    shifting every record below it by one.
    """
    for pattern in _ANCHOR_RES:
        starts = [i for i, l in enumerate(lines) if pattern.match(l)]
        if len(starts) != slots or starts[0] != 0:
            continue
        bounds = starts + [len(lines)]
        return [" ".join(lines[a:b]).strip()
                for a, b in zip(bounds, bounds[1:])]
    return None


def _align_cell(cell: str, slots: int) -> list[str] | None:
    """Return exactly `slots` values for one cell, or None if undecidable."""
    lines = _cell_lines(cell)
    if not lines:
        return [""] * slots
    if len(lines) == slots:
        return lines
    if len(lines) == 1:
        # One value governing every record: a date the source merged
        # vertically, a course examined three times in one sitting.
        return [lines[0]] * slots
    if len(lines) > slots:
        folded = _fold_continuations(lines, slots)
        if len(folded) == slots:
            return folded
        return _anchor_groups(lines, slots)
    # Fewer lines than records: a cell whose separator the extractor ate.
    # Anchors can still cut it if two records share a line ("10:00 12:00").
    return _anchor_groups(lines, slots)


def _split_stacked(row: list[str]) -> tuple[list[list[str]], bool]:
    """
    One printed row can hold several records stacked inside its cells.

    Three times, three rooms and three examiners on three lines each are three
    exams, not one. The modal line count decides how many, and each cell is
    then aligned to that count on its own terms: a single line broadcasts to
    every record, a wrapped line folds back into its predecessor, and a cell
    that agrees with neither is cut at its anchor pattern.

    Returns (records, unresolved). `unresolved` is True only when a cell could
    not be aligned at all and was broadcast whole -- a much narrower flag than
    the earlier `ragged`, which fired whenever any two cells disagreed on line
    count even where alignment then succeeded. It is what sets needs_review,
    so it should mean "look at this", not "line counts differed".

    NOTE: this only fires when the extractor emits CELL_BREAK. If _render_table
    in extract_file_contents collapses intra-cell newlines to spaces, the line
    structure is gone before this sees the row and nothing downstream can
    recover it -- preserving those newlines is the precondition for the whole
    function. Better still, split by word y-coordinates inside the extractor,
    where the page geometry says outright which lines belong together.
    """
    counts = [len(_cell_lines(c)) or 1 for c in row]
    multi = [n for n in counts if n > 1]
    if not multi:
        return [row], False

    slots = max(set(multi), key=multi.count)
    if slots < 2:
        return [row], False

    columns: list[list[str]] = []
    unresolved = False
    for cell in row:
        aligned = _align_cell(cell, slots)
        if aligned is None:
            unresolved = True
            aligned = [" ".join(_cell_lines(cell))] * slots
        columns.append(aligned)

    records = [[col[s] for col in columns] for s in range(slots)]
    return records, unresolved


def rows_from_table(
    block: str,
    fallback_header: list[str] | None = None,
) -> tuple[list[Row], list[str], list[str]]:
    """Return (rows, header, captions)."""
    header, body, captions = parse_markdown_table(block, fallback_header)
    if not header or not body:
        return [], [], captions

    recovered = bool(fallback_header) and header == list(fallback_header)
    body = _forward_fill(body)
    names = [h or f"col{i + 1}" for i, h in enumerate(header)]

    out: list[Row] = []
    for row in body:
        records, unresolved = _split_stacked(row)
        for record in records:
            values = {n: v.replace(CELL_BREAK, " ").strip()
                      for n, v in zip(names, record)}
            if not any(values.values()):
                continue
            r = Row(values, len(out), needs_review=unresolved)
            r.header_recovered = recovered
            out.append(r)
    return out, header, captions


# ---------------------------------------------------------------------------
# chunking
# ---------------------------------------------------------------------------

def _make_counter(token_counter=None):
    """
    Return a callable str -> int.

    Uses tiktoken when available. The fallback is a chars/4 estimate, which
    is close enough for English prose but runs ~25% low on code and tables,
    so pass your own tokenizer if you are near a hard embedding limit.
    """
    if token_counter is not None:
        return token_counter
    try:
        import tiktoken
        enc = tiktoken.get_encoding('cl100k_base')
        return lambda s: len(enc.encode(s, disallowed_special=()))
    except Exception:
        return lambda s: max(1, round(len(s) / 4))


def _is_heading_line(line: str) -> bool:
    """
    True if a line looks like a heading (numbered, short title-like, upper case, ...) rather than body text or a table row.
    """
    s = line.strip()
    if not s: return False
    # Checked before the numbered-heading rule, which would otherwise claim it.
    if _DATE_ROW_RE.match(s): return False
    # A row of a value table, not a heading. `s.endswith(":")` below already
    # rejects a trailing colon; this catches an assignment mid-line.
    if _ASSIGNMENT_RE.search(s): return False
    if _NUMERIC_ROW_RE.match(s): return False
    if _NUM_HEAD_RE.match(s): return True
    if len(s) > 80 or s.endswith((".", ",", ";", ":")): return False
    words = s.split()
    # `s == s.upper()` rejected "ΕΞΑΜΗΝΟ 7ο": the Greek ordinal marker is a
    # lowercase omicron, so an otherwise all-caps heading failed the test and
    # the section stack lost the one field that tells two identical course
    # rows apart. Allow a couple of lowercase characters instead.
    #
    # KNOWN ISSUE: this accepts only ALL-CAPS lines, so the guide's title-case
    # headings ("Μερική Φοίτηση", "Εξετάσεις") are rejected and never pushed.
    # Nothing pops the stack either, so every chunk on pages 17-29 is filed
    # under the last all-caps line seen -- "ΤΟΜΕΑΣ ΣΥΣΤΗΜΑΤΩΝ ΚΑΙ ΑΥΤΟΜΑΤΟΥ
    # ΕΛΕΓΧΟΥ (Σ&ΑΕ)" -- which is wrong for all of them. Table records route
    # around it via captions and _banner_semester; `section` itself is not
    # trustworthy enough to show the model until this is fixed.
    lowercase = sum(1 for c in s if c.islower())
    if (1 <= len(words) <= 8 and lowercase <= 2
            and any(c.isupper() for c in s)): return True
    return False


def _parse_blocks(text: str, detect_headings: bool = True) -> list[dict]:
    """
    Turn extracted text into typed blocks carrying positional context.

    Block kinds: 'prose', 'table', 'code'. Each records the page / slide /
    sheet it appeared under and the heading stack above it, so a chunk built
    from these blocks can say exactly where it came from.
    """

    blocks: list[dict] = []
    page = slide = sheet = None
    headings: list[tuple[int, str]] = []

    def section_path() -> list[str]:
        """Titles of the headings currently open, outermost first."""
        return [h[1] for h in headings]

    def push_heading(level: int, title: str) -> None:
        """
        Open a heading at ``level``, closing any open heading at the same or a deeper level.
        """
        while headings and headings[-1][0] >= level:
            headings.pop()
        headings.append((level, title))

    def new_block(kind: str) -> dict:
        """Start a block of ``kind`` at the current page/slide/sheet and section."""
        return {'kind': kind, 'lines': [], 'page': page, 'slide': slide,
                'sheet': sheet, 'section': section_path()}

    current: dict | None = None
    in_fence = False

    def flush() -> None:
        """Finish the current block and keep it if it has any text."""
        nonlocal current
        if current and any(l.strip() for l in current['lines']):
            current['text'] = '\n'.join(current['lines']).strip()
            del current['lines']
            blocks.append(current)
        current = None

    for raw in text.split('\n'):
        line = raw.rstrip()

        if _FENCE_RE.match(line):
            if in_fence:
                if current is None: current = new_block('code')
                current['lines'].append(line)
                flush()
                in_fence = False
            else:
                flush()
                in_fence = True
                current = new_block('code')
                current['lines'].append(line)
            continue

        if in_fence:
            if current is None:
                current = new_block('code')
            current['lines'].append(line)
            continue

        m = _PAGE_RE.match(line.strip())
        if m:
            flush()
            page = int(m.group(1))
            continue
        m = _SLIDE_RE.match(line.strip())
        if m:
            flush()
            slide = int(m.group(1))
            headings = []
            continue
        m = _SHEET_RE.match(line.strip())
        if m:
            flush()
            sheet = m.group(1).strip()
            headings = []
            continue
        m = _MD_HEAD_RE.match(line)
        if m:
            flush()
            push_heading(len(m.group(1)), m.group(2).strip())
            continue

        if not line.strip():
            flush()
            continue

        if _TABLE_RE.match(line):
            if current is None or current['kind'] != 'table':
                flush()
                current = new_block('table')
            current['lines'].append(line)
            continue

        if detect_headings and _is_heading_line(line) and (
                current is None or current['kind'] != 'prose'):
            flush()
            push_heading(3, line.strip())
            continue

        if current is None or current['kind'] != 'prose':
            flush()
            current = new_block('prose')
        current['lines'].append(line)

    flush()
    return blocks


@dataclass
class Chunk:
    """
    One chunk ready for indexing.

    Attributes:
        text:     The chunk's text.
        metadata: Where it came from and what it is (section, page, kind, ...).
    """
    text: str
    metadata: dict = field(default_factory=dict)

    def embed_text(self) -> str:
        """
        Text that is embedded: a short header (document title or file name, section) followed by the chunk text.
        """
        m = self.metadata
        bits = []
        for key in ('document_title', 'filename'):
            if m.get(key):
                bits.append(str(m[key]))
                break

        # `section` and `pages` are a list and a list of ints INSIDE this module,
        # but funcs.metadata_schema.normalize() rewrites them into strings
        # before indexing.build_nodes() calls embed_text(). Joining a string
        # with " > " iterates its characters, and "32"[0]-"32"[-1] is "3-2", so
        # every node was embedded behind a prefix like
        #
        #     [Β > α > θ > μ > ο > λ > ό > γ > η > σ > η | pages 3-2]
        #
        # That prefix is what gets embedded and BM25-indexed. Both shapes are
        # accepted now rather than assuming the pre-normalisation one.
        section = m.get('section')
        if section:
            bits.append(section if isinstance(section, str)
                        else " > ".join(str(s) for s in section))
        if m.get('sheet'):
            bits.append(f"sheet {m['sheet']}")
        if m.get('slide'):
            bits.append(f"slide {m['slide']}")
        pages = m.get('pages')
        if pages:
            if isinstance(pages, str):
                # Already the display form: "31" or "31-33".
                bits.append(f"pages {pages}" if "-" in pages else f"page {pages}")
            elif len(pages) == 1:
                bits.append(f"page {pages[0]}")
            else:
                bits.append(f"pages {pages[0]}-{pages[-1]}")
        header = ' | '.join(bits)
        return f"[{header}]\n{self.text}" if header else self.text

    def to_dict(self) -> dict:
        """``{'text': ..., 'metadata': ...}`` for JSON export."""
        return {'text': self.text, 'metadata': self.metadata}


def _split_table(text: str, max_tokens: int, count) -> list[str]:
    """
    Split a markdown table by rows, repeating the header in every part.

    Without the repeat, part two is a grid of bare values whose columns mean
    nothing - the exact failure that makes table retrieval useless.
    """

    lines = [l for l in text.split('\n') if l.strip()]
    if not lines:
        return []
    header = [lines[0]]
    body_start = 1
    if len(lines) > 1 and _TABLE_SEP_RE.match(lines[1]):
        header.append(lines[1])
        body_start = 2
    rows = lines[body_start:]
    if not rows:
        return ['\n'.join(header)]

    head_txt = '\n'.join(header)
    head_cost = count(head_txt)
    if head_cost >= max_tokens:
        return ["\n".join(lines)]

    def greedy(rs):
        """
        Pack table rows into parts that fit ``max_tokens``, repeating the header in each part.
        """
        parts, buf = [], []
        for row in rs:
            trial = head_txt + "\n" + '\n'.join(buf + [row])
            if buf and count(trial) > max_tokens:
                parts.append(head_txt + '\n' + '\n'.join(buf))
                buf = [row]
            else:
                buf.append(row)
        if buf:
            parts.append(head_txt + '\n' + '\n'.join(buf))
        return parts

    parts = greedy(rows)
    if len(parts) < 2:
        return parts

    # Greedy packing leaves a stub last part (14 rows, 14 rows, 1 row). Spread
    # the rows evenly instead, so no chunk is a lone orphan row.
    n = len(parts)
    per = -(-len(rows) // n)
    even = [head_txt + '\n' + '\n'.join(rows[i: i + per])
            for i in range(0, len(rows), per)]
    if len(even) <= n and all(count(part) <= max_tokens for part in even):
        return even
    return parts


def _split_code(text: str, max_tokens: int, count) -> list[str]:
    """Split code into parts of at most ``max_tokens``, only at line boundaries."""
    lines = text.split('\n')
    parts, buf = [], []
    for line in lines:
        if buf and count("\n".join(buf + [line])) > max_tokens:
            parts.append('\n'.join(buf))
            buf = [line]
        else:
            buf.append(line)
    if buf:
        parts.append('\n'.join(buf))
    return parts


def _sentences(text: str) -> list[str]:
    """Split text into sentences, re-joining splits after abbreviations."""
    parts = _SENT_RE.split(text)
    out: list[str] = []
    for part in parts:
        if out:
            tail = out[-1].rstrip()
            last = tail.split()[-1].rstrip(".").lower() if tail.split() else ""
            if last in _ABBREV or (len(last) == 1 and last.isalpha()):
                out[-1] = out[-1] + " " + part
                continue
        out.append(part)
    return [s for s in out if s.strip()]


def _split_prose(text: str, max_tokens: int, count) -> list[str]:
    """Split prose into parts of at most ``max_tokens``, at sentence boundaries."""
    pieces, buf = [], ""
    for sent in _sentences(text):
        candidate = f"{buf} {sent}".strip()
        if buf and count(candidate) > max_tokens:
            pieces.append(buf)
            buf = sent
        else:
            buf = candidate
        while count(buf) > max_tokens:
            words, take = buf.split(), []
            if not words:
                buf = ''
                break
            while words and count(" ".join(take + [words[0]])) <= max_tokens:
                take.append(words.pop(0))
            if not take:
                take = [words.pop(0)]
            pieces.append(" ".join(take))
            buf = " ".join(words)
    if buf.strip():
        pieces.append(buf)
    return pieces


def _tail(text: str, budget: int, count) -> str:
    """
    The last whole sentences of ``text`` that fit in ``budget`` tokens (used as overlap).
    """
    out: list[str] = []
    for sent in reversed(_sentences(text)):
        if count(" ".join([sent] + out)) > budget:
            break
        out.insert(0, sent)
    return " ".join(out).strip()


def _absorb_runts(chunks: list[Chunk], min_tokens: int, max_tokens: int,
                  count) -> list[Chunk]:
    """Fold undersized chunks into a neighbour when the types agree."""
    out: list[Chunk] = []
    for c in chunks:
        if (out and c.metadata["n_tokens"] < min_tokens
                and out[-1].metadata.get("kind") == c.metadata.get("kind")
                and out[-1].metadata.get("pages") == c.metadata.get("pages")
                and count(out[-1].text + "\n\n" + c.text) <= max_tokens):
            prev = out[-1]
            prev.text = prev.text + "\n\n" + c.text
            prev.metadata["n_chars"] = len(prev.text)
            prev.metadata["n_tokens"] = count(prev.text)
            continue
        out.append(c)
    return [c for c in out if c.text.strip()]


def _record_chunks(
    block: dict,
    base: dict,
    source,
    count,
    fallback_header: list[str] | None = None,
    banner: str | None = None,
) -> tuple[list[Chunk], list[str]]:
    """
    One chunk per table row, with the columns promoted to metadata.

    A row sliced out of a markdown grid loses its header and, where the source
    merged cells vertically, its date. Rendering each row with its own field
    names makes it answerable on its own, and the section heading still lets
    parent expansion put the whole table back together when a question needs
    neighbouring rows.

    `banner` is the semester line nearest this table -- see _banner_for. It is
    treated as a caption, because that is what it is; the schedule simply
    prints it in the page header rather than inside the grid.

    Returns (chunks, header) so the caller can offer this table's header to the
    next one, which is how a table continuing onto the following page gets its
    columns back.
    """
    rows, header, captions = rows_from_table(block['text'], fallback_header)
    if not rows:
        return [], header

    # Prepended, so a banner printed inside the table still wins if both exist.
    if banner:
        captions = [banner] + list(captions)

    out: list[Chunk] = []
    seen: set[str] = set()

    for row in rows:
        body = row.render().strip()
        if not body:
            continue
        # Two identical records are the same exam printed twice; keep one.
        key = hashlib.sha1(" ".join(body.split()).lower().encode()).hexdigest()
        if key in seen:
            continue
        seen.add(key)

        meta: dict = {
            **base,
            'kind': 'table_record',
            'n_chars': len(body),
            'n_tokens': count(body),
            'hash': key[:16],
        }
        if source:
            meta['source'] = str(source)
        if block['page'] is not None:
            meta['pages'] = [block['page']]
        if block['section']:
            meta['section'] = block['section']
        if captions:
            meta['table_caption'] = list(captions)
        for key_name in ('slide', 'sheet'):
            if block[key_name] is not None:
                meta[key_name] = block[key_name]
        if row.needs_review:
            meta['needs_review'] = True
        if row.header_recovered:
            meta['header_recovered'] = True

        # Column names become filterable metadata, so where={"ΜΑΘΗΜΑ": ...}
        # reaches chunk_metadata ->> 'ΜΑΘΗΜΑ' without any extra mapping.
        for name, value in row.fields.items():
            if value and name not in _RESERVED_META and name not in base:
                meta[name] = value

        canonical = table_fields.canonical_fields(row.fields, captions=captions)
        for name, value in canonical.items():
            if name not in _RESERVED_META and name not in base:
                meta[name] = value
        ids = table_fields.row_identifiers(canonical)
        if ids:
            meta['identifiers'] = ids

        out.append(Chunk(text=body, metadata=meta))

    return out, header


def chunk_text(
    text: str,
    *,
    source: str | None = None,
    max_tokens: int = 512,
    overlap_tokens: int = 64,
    min_tokens: int = 32,
    token_counter=None,
    detect_headings: bool = True,
    respect_pages: bool = False,
    isolate_tables: bool = True,
    drop_duplicates: bool = True,
    record_chunking: bool = True,
    extra_metadata: dict | None = None
) -> list[Chunk]:
    """
    Split extracted text into chunks.

    Args:
        text:            The document text.
        source:          Source name stored in each chunk's metadata.
        max_tokens:      Size limit of a chunk.
        overlap_tokens:  Text of the previous chunk repeated at the start of the
                         next (capped at half of ``max_tokens``).
        min_tokens:      Smaller chunks are merged with a neighbour.
        token_counter:   Function counting tokens (default: tiktoken if
                         installed, else a chars/4 estimate).
        detect_headings: Track headings to build section paths.
        respect_pages:   Never let a chunk cross a page boundary.
        isolate_tables:  Keep tables in chunks of their own.
        drop_duplicates: Drop short chunks (up to a quarter of ``max_tokens``)
                         whose text already appeared, e.g. repeated headers
                         and footers.
        record_chunking: Emit one chunk per row for record-like tables.
        extra_metadata:  Added to every chunk's metadata.

    Returns:
        The chunks, in document order.
    """

    count = _make_counter(token_counter)
    blocks = _parse_blocks(text, detect_headings=detect_headings)
    base = dict(extra_metadata or {})

    # An overlap wider than half the budget would echo most of the previous
    # chunk into this one, inflating the index with duplicate text.
    overlap_tokens = max(0, min(overlap_tokens, max_tokens // 2))
    # max_tokens is a hard ceiling *including* any overlap that gets prepended,
    # so prose is packed to a smaller budget to leave room for it. Otherwise a
    # chunk sized to an embedding model's exact limit overflows once the tail
    # is added, and the model silently truncates it.
    prose_budget = max(min_tokens, max_tokens - overlap_tokens)

    # 1. break oversized blocks down
    units: list[dict] = []
    records: list[tuple[int, Chunk]] = []
    # Header of the last table seen, by column count, with the page it was on.
    # Offered to the next table only if that table is on the same page or the
    # next one -- a same-width table five pages later is a different table.
    #
    # NOTE: on a source without page markers (HTML) `page` is None throughout,
    # the proximity test always passes, and any same-width table can donate its
    # header. Tighten this before trusting it on the web schedule.
    carry: dict[int, tuple[int | None, list[str]]] = {}
    # Semester banners, collected once up front. Matched to tables by block
    # distance rather than by page -- see _semester_candidates.
    banners = _semester_candidates(blocks)

    for order, b in enumerate(blocks):
        body = b['text']

        # Tables are chunked by row rather than by budget, whatever their
        # size. These bypass packing and runt-absorption below: both exist to
        # build chunks of a useful size out of prose, and both would glue the
        # records straight back into the grid they came from.
        if record_chunking and b['kind'] == 'table':
            fallback = None
            for width, (page, head) in carry.items():
                near = (page is None or b['page'] is None
                        or abs((b['page'] or 0) - (page or 0)) <= 1)
                if near and _table_width(b['text']) == width:
                    fallback = head
                    break

            produced, header = _record_chunks(
                b, base, source, count, fallback,
                _banner_for(order, banners),
            )
            if header and _looks_like_header(header):
                carry[len(header)] = (b['page'], header)
            if produced:
                records.extend((order, c) for c in produced)
                continue

        budget = max_tokens if b['kind'] in ('table', 'code') else prose_budget
        if count(body) <= budget:
            units.append({**b, '_order': order, 'text': body,
                          'part': None, 'parts': None})
            continue
        if b['kind'] == 'table':
            pieces = _split_table(body, budget, count)
        elif b['kind'] == 'code':
            pieces = _split_code(body, budget, count)
        else:
            pieces = _split_prose(body, budget, count)
        for i, piece in enumerate(pieces, 1):
            units.append({**b, '_order': order, 'text': piece,
                          'part': i, 'parts': len(pieces)})

    # 2. pack units into chunks, recording why each break happened
    packed: list[dict] = []
    cur: list[dict] = []
    cur_reason = 'start'

    def cur_tokens() -> int:
        """Token count of the chunk being built."""
        return count('\n\n'.join(u['text'] for u in cur)) if cur else 0

    for u in units:
        if not cur:
            cur = [u]
            continue
        prev = cur[-1]
        structural = (
            (isolate_tables and (u['kind'] == 'table') != (prev['kind'] == 'table'))
            or (respect_pages and u['page'] != prev['page'])
            or u['slide'] != prev['slide']
            or u['sheet'] != prev['sheet']
            or (u['section'] != prev['section'] and cur_tokens() >= min_tokens)
        )
        # Tables and code were split against max_tokens, so measure the pack
        # limit the same way; otherwise a lone table sized between prose_budget
        # and max_tokens trips a needless break.
        limit = max_tokens if any(
            x['kind'] in ('table', 'code') for x in cur + [u]) else prose_budget
        oversize = count(
            "\n\n".join([x['text'] for x in cur] + [u['text']])) > limit
        if structural or oversize:
            packed.append({'units': cur, 'reason': cur_reason})
            cur = [u]
            # Overlap exists to rescue context lost at an arbitrary cut. A cut
            # at a section or page boundary is not arbitrary, so overlap is
            # reserved for size-driven splits.
            cur_reason = 'structure' if structural else 'size'
        else:
            cur.append(u)

    if cur:
        packed.append({"units": cur, "reason": cur_reason})

    ordered: list[tuple[int, Chunk]] = []
    seen: set[str] = set()
    prev_prose = ""

    for entry in packed:
        group, reason = entry['units'], entry['reason']
        body = '\n\n'.join(u['text'] for u in group).strip()
        if not body:
            continue
        kinds = {u['kind'] for u in group}
        kind = kinds.pop() if len(kinds) == 1 else 'mixed'

        overlapped = False
        if overlap_tokens and kind == 'prose' and prev_prose and reason == 'size':
            room = min(overlap_tokens, max_tokens - count(body))
            tail = _tail(prev_prose, room, count) if room > 0 else ''
            if tail and count(tail + "\n" + body) <= max_tokens:
                body = tail + "\n" + body
                overlapped = True
        prev_prose = body if kind == 'prose' else ""

        # Dedup is aimed at repeated headers and footers, which are short. A
        # long passage that repeats verbatim is more likely to be real content
        # - a restated clause, a recurring table - and dropping it would lose
        # its page metadata, so only boilerplate-sized chunks are collapsed.
        if drop_duplicates and count(body) <= max(1, max_tokens // 4):
            key = hashlib.sha1(" ".join(body.split()).lower().encode()).hexdigest()
            if key in seen:
                continue
            seen.add(key)

        pages = sorted({u['page'] for u in group if u['page'] is not None})
        meta = {
            **base,
            'kind': kind,
            'n_chars': len(body),
            'n_tokens': count(body),
            'hash': hashlib.sha1(body.encode()).hexdigest()[:16]
        }

        if overlapped:
            meta['has_overlap'] = True
        if source:
            meta['source'] = str(source)
        if pages:
            meta['pages'] = pages
        section = group[0]['section']
        if section:
            meta['section'] = section
        for key in ('slide', 'sheet'):
            val = group[0][key]
            if val is not None:
                meta[key] = val
        parts = [u for u in group if u['parts']]
        if parts:
            meta['part'] = f"{parts[0]['part']}/{parts[0]['parts']}"
        ordered.append((group[0]['_order'], Chunk(text=body, metadata=meta)))

    # 4. merge or drop runt chunks, then restore document order
    merged = _absorb_runts([c for _, c in ordered], min_tokens, max_tokens, count)
    keep = {id(c) for c in merged}
    chunks = [pair for pair in ordered if id(pair[1]) in keep] + records
    chunks.sort(key=lambda pair: pair[0])
    chunks = [c for _, c in chunks]

    for i, c in enumerate(chunks):
        c.metadata['index'] = i
        c.metadata['total'] = len(chunks)
        c.metadata['id'] = f"{Path(source).stem if source else 'doc'}-{i:04d}"

    return chunks


# --------------------------------------------------------------------------
# ingest health
# --------------------------------------------------------------------------

def table_extraction_report(chunks: list[Chunk]) -> dict:
    """
    Rows whose date the pipeline could see but did not capture.

    Not "how many rows lack a date" -- most corpora have tables that legitimately
    have no date column, and a curriculum listing scoring 0% is correct. The
    signal is a date sitting in the row's own text with nothing in date_iso,
    date_md or date_note to match it: the value was there and the header
    mapping dropped it.

    `needs_review` now counts rows where a stacked cell could not be aligned at
    all, not rows whose cells merely disagreed on line count, so it should be a
    short list worth reading rather than a background rate.
    """
    records = [c for c in chunks if c.metadata.get('kind') == 'table_record']

    orphans = []
    for c in records:
        if any(c.metadata.get(k) for k in ('date_iso', 'date_md', 'date_note')):
            continue
        if table_fields.date_shaped(c.text):
            orphans.append(c)

    dated = [c for c in records
             if c.metadata.get('date_iso') or c.metadata.get('date_md')]

    return {
        'chunks': len(chunks),
        'records': len(records),
        'dated': len(dated),
        'orphan_dates': len(orphans),
        'with_semester': sum(1 for c in records if c.metadata.get('semester')),
        'needs_review': sum(1 for c in records if c.metadata.get('needs_review')),
        'headerless': sum(1 for c in records if c.metadata.get('header_recovered')),
        'no_course': sum(1 for c in records if not c.metadata.get('course')),
    }


# --------------------------------------------------------------------------
# document properties
# --------------------------------------------------------------------------

def _clean_property(value):
    """
    Clean a document property (e.g. title): collapse whitespace; None for placeholders, tool names or file names.
    """
    if value is None:
        return None
    s = " ".join(str(value).split())
    if not s or s.lower() in _PLACEHOLDERS:
        return None
    if _TOOL_TITLE_RE.match(s) or _FILENAME_TITLE_RE.match(s):
        return None
    return s


def _pdf_date(value):
    """
    Convert a PDF date ('D:YYYYMMDDHHMMSS...') to ISO format; other values are cleaned as is.
    """
    if not value:
        return None
    m = _PDF_DATE_RE.match(str(value).strip())
    if not m:
        return _clean_property(value)
    y, mo, d, h, mi, s = (m.group(i) or '00' for i in range(1, 7))
    return f"{y}-{mo}-{d}T{h}:{mi}:{s}"


def _pdf_metadata(p: Path) -> dict:
    """Title, author, subject, dates and page count from a PDF's info dictionary."""
    with open(p, 'rb') as fh:
        reader = PdfReader(fh)
        info = reader.metadata or {}
        n_pages = len(reader.pages)
    return {
        'title': _clean_property(info.get('/Title')),
        'author': _clean_property(info.get('/Author')),
        'subject': _clean_property(info.get('/Subject')),
        'creator': _clean_property(info.get('/Creator')),
        'producer': _clean_property(info.get("/Producer")),
        'created': _pdf_date(info.get('/CreationDate')),
        'modified': _pdf_date(info.get('/ModDate')),
        'n_pages': n_pages
    }


def _ooxml_metadata(p: Path) -> dict:
    """Title, author and dates from an Office file's docProps/core.xml."""
    out: dict = {}
    with zipfile.ZipFile(p) as z:
        if 'docProps/core.xml' not in z.namelist():
            return out
        root = ET.fromstring(z.read('docProps/core.xml'))
        for el in root.iter():
            name = el.tag.rpartition("}")[2]
            key = _OOXML_PROPS.get(name)
            if key:
                cleaned = _clean_property(el.text)
                if cleaned:
                    out[key] = cleaned
    return out


def _epub_metadata(p: Path) -> dict:
    """Title, author, language and date from an EPUB's package file."""
    out: dict = {}
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        if "META-INF/container.xml" not in names:
            return out
        root = ET.fromstring(z.read('META-INF/container.xml'))
        opf = next((el.get('full-path') for el in root.iter()
                    if el.tag.rpartition("}")[2] == 'rootfile'), None)
        if not opf or opf not in names:
            return out
        pkg = ET.fromstring(z.read(opf))
        wanted = {'title': "title", 'creator': 'author', 'language': 'language',
                  'publisher': 'publisher', 'date': 'created'}
        for el in pkg.iter():
            key = wanted.get(el.tag.rpartition("}")[2])
            if key and key not in out:
                cleaned = _clean_property(el.text)
                if cleaned:
                    out[key] = cleaned
    return out


def document_metadata(path) -> dict:
    """
    Pull embedded properties (title, author, dates) out of a file.

    These are real fields stored by the authoring tool, not guesses from the
    text, so they cost nothing and don't hallucinate. Often empty - plenty of
    documents ship with blank properties - so treat everything as optional.
    """
    p = Path(path)
    meta: dict = {'filename': p.name, 'ext': p.suffix.lower()}
    try:
        meta['size_bytes'] = p.stat().st_size
    except OSError:
        pass

    suffix = p.suffix.lower()
    try:
        if suffix == '.pdf':
            meta.update(_pdf_metadata(p))
        elif suffix in ('.docx', '.pptx', '.xlsx', '.xlsm'):
            meta.update(_ooxml_metadata(p))
        elif suffix == '.epub':
            meta.update(_epub_metadata(p))
    except Exception:
        pass
    return {k: v for k, v in meta.items() if v not in (None, "", [])}


# --------------------------------------------------------------------------
# entry points
# --------------------------------------------------------------------------

def chunk_document(path, *, include_document_metadata: bool = True, **kwargs) -> list[Chunk]:
    """
    Extract a file and chunk it by tokens; file and document properties are added to every chunk's metadata.
    """
    p = Path(path)
    text = extract(p)
    extra = dict(kwargs.pop('extra_metadata', None) or {})
    if include_document_metadata:
        doc = document_metadata(p)
        extra['filename'] = doc.get('filename', p.name)
        if doc.get('title'):
            extra['document_title'] = doc['title']
        if doc.get('author'):
            extra['document_author'] = doc['author']
        if doc.get('created'):
            extra['document_created'] = doc['created']
    return chunk_text(text, source=str(p), extra_metadata=extra, **kwargs)


def to_jsonl(chunks: list[Chunk], path) -> Path:
    """Write chunks to a JSON Lines file, one chunk per line; returns the path."""
    out = Path(path)
    with out.open('w', encoding='utf-8') as fh:
        for c in chunks:
            fh.write(json.dumps(c.to_dict(), ensure_ascii=False) + '\n')
    return out


def chunk_by_chars(text: str, *, max_chars: int = 2000, overlap_chars: int = 200,
                   min_chars: int = 128, **kwargs) -> list[Chunk]:
    """
    Structure-aware chunking sized in characters.

    Everything chunk_text() does - table integrity, page and section
    metadata, overlap policy - measured with len() rather than a tokenizer.
    Fully deterministic and dependency-free, which is the main reason to
    prefer it: no tiktoken, no estimate drift on code and tables.

    Rough conversion for English prose: 1 token is about 4 characters, so
    max_chars=2000 lands near a 512-token budget. Non-Latin scripts and
    dense markup break that ratio badly in both directions, so if you are
    feeding a model with a hard token limit, size in tokens instead.
    """
    kwargs.pop("token_counter", None)
    chunks = chunk_text(text, max_tokens=max_chars, overlap_tokens=overlap_chars,
                        min_tokens=min_chars, token_counter=len, **kwargs)

    for c in chunks:
        c.metadata.pop('n_tokens', None)
        c.metadata['size_unit'] = "chars"
    return chunks


def chunk_document_by_chars(path, *, max_chars: int = 2000, overlap_chars: int = 200,
                            min_chars: int = 128, include_document_metadata: bool = True,
                            **kwargs) -> list[Chunk]:
    """
    Extract a file and chunk it by characters (the 'char' strategy).

    Same as ``chunk_document`` but sizes are measured in characters, via
    ``chunk_by_chars``: ``max_chars`` per chunk, ``overlap_chars`` of overlap,
    ``min_chars`` minimum.
    """
    p = Path(path)
    text = extract(p)
    extra = dict(kwargs.pop('extra_metadata', None) or {})
    if include_document_metadata:
        doc = document_metadata(p)
        extra['filename'] = doc.get('filename', p.name)
        for src, dst in (('title', 'document_title'), ('author', 'document_author'),
                         ('created', 'document_created')):
            if doc.get(src):
                extra[dst] = doc[src]
    return chunk_by_chars(text, max_chars=max_chars, overlap_chars=overlap_chars,
                          min_chars=min_chars, source=str(p), extra_metadata=extra, **kwargs)


DEFAULT_SEPARATORS = ["\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", ""]


def _recursive_split(text: str, size: int, seps: list[str]) -> list[str]:
    """
    Split text into pieces of at most ``size`` characters, trying each separator in ``seps`` in turn.
    """
    if len(text) <= size:
        return [text] if text else []
    sep = seps[0] if seps else ""
    rest = seps[1:] if len(seps) > 1 else [""]
    if sep == "":
        return [text[i: i + size] for i in range(0, len(text), size)]

    pieces: list[str] = []
    parts = text.split(sep)
    for i, part in enumerate(parts):
        piece = part + (sep if i < len(parts) - 1 else "")
        if not piece:
            continue
        if len(piece) <= size:
            pieces.append(piece)
        else:
            pieces.extend(_recursive_split(piece, size, rest))
    return pieces


def split_chars(text: str, size: int = 2000, overlap: int = 200,
                separators: list[str] | None = None, strip: bool = True) -> list[str]:
    """
    Split a raw string into overlapping windows of at most `size` characters.

    Prefers to break at a paragraph, then a line, then a sentence, then a
    word, only cutting mid-word when a single unbroken run exceeds `size`.
    Returns plain strings - no metadata, no structural awareness. If your
    text came from textextract, chunk_by_chars() is the better choice; it
    costs nothing extra and keeps tables and page numbers intact.
    """
    if not text or not text.strip():
        return []
    if size <= 0:
        raise ValueError("size must be positive")
    overlap = max(0, min(overlap, size // 2))

    pieces = _recursive_split(text, size, list(separators or DEFAULT_SEPARATORS))

    chunks: list[str] = []
    buf = ''
    for piece in pieces:
        if buf and len(buf) + len(piece) > size:
            chunks.append(buf)
            tail = buf[-overlap:] if overlap else ""
            if tail and not tail[0].isspace():
                space = tail.find(" ")
                tail = tail[space + 1:] if space != -1 else ""
            buf = tail + piece
            while len(buf) > size:
                chunks.append(buf[:size])
                buf = buf[size:]
        else:
            buf += piece
    if buf:
        chunks.append(buf)

    out = [c.strip() if strip else c for c in chunks]
    return [c for c in out if c]