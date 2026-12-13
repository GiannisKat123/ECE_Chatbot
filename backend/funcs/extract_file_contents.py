"""
Plain-text extraction for every supported upload format.

``extract(path)`` picks a reader from ``REGISTRY`` by file extension and
returns the file's text, tidied (normalised newlines and spaces, at most one
blank line in a row). ``SUPPORTED`` is the set of extensions with a reader;
``register()`` adds one.

Formats: plain text and code, CSV/TSV, JSON/JSONL (record lists rendered as
"key: value" blocks), HTML/XML, DOCX, PPTX (slides + notes), XLSX, PDF,
RTF, EPUB and Jupyter notebooks.

PDF extraction (``extract_pdf``) is layout-aware: it uses pdfplumber word
coordinates to find tables and text columns, keeps table rows together,
splits rows that were merged visually, and can mark page boundaries. A
simpler pypdf path is used when layout is off.

Optional libraries are imported only when their format is read; a missing
one raises ``MissingDependency`` naming the package to install. Unreadable
files raise ``ExtractionError``.
"""
from __future__ import annotations
import csv
import io
import json
import re
import logging
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from xml.etree import ElementTree as ET
import tempfile
import importlib

# NOTE: openpyxl / pdfplumber / striprtf / pypdf are NOT imported here any more.
# They were imported at module scope while the readers also called _require()
# for them, which meant a missing optional dependency raised ImportError when
# this module was first imported -- MissingDependency could never be raised and
# the whole extractor became unimportable because of one unused format.

logger = logging.getLogger(__name__)

__all__ = ['extract', 'extract_bytes', 'extract_pdf', 'pdf_needs_ocr', 'register',
           'SUPPORTED', 'ExtractionError', 'MissingDependency']

class ExtractionError(Exception): """Raised when a file cannot be parsed"""

class MissingDependency(Exception): """Raised when an optional library is needed but not installed"""

_ENCODINGS = ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1')
_FENCE = '`' * 3

# --------------------------- record-shaped JSON ---------------------------
# A scraped directory is a list of flat objects. Dumped as indented JSON it
# becomes prose, so the chunker splits it by character budget and one person's
# contact_hours lands in the middle of a run of other people's biographies --
# retrievable by nobody. Rendered as a markdown table it goes down the same
# path the exam schedule already takes: one record per chunk, every field
# promoted to metadata, examiners and names in `identifiers`.

# Internal ids and the concatenated blob some scrapers keep beside the parsed
# fields. Neither answers anything and both cost tokens in every row.
_JSON_DROP = {"id", "uuid", "_id", "page_context", "raw", "html"}

# Renamed on the way out so they land on keys the rest of the pipeline already
# understands. 'source' is reserved by the chunker and would be dropped
# silently; 'url' is LLM-visible and shows up in citations.
_JSON_RENAME = {"source": "url", "link": "profile_link"}

# Columns that are present on every record go first, so that _forward_fill --
# which carries a value down into LEADING blank cells only -- stops at the
# first column and never invents a value for a sparse field.
_JSON_LEAD = ("lastname", "firstname", "name", "fullname", "title", "course")

_JSON_MAX_COLUMNS = 40

# Fields that title a document record rather than belonging to its body.
_JSON_TITLE_KEYS = ("page_title", "title", "name", "heading")
_JSON_URL_KEYS = ("page_link", "url", "link", "source")

_JSON_MAX_VALUE_CHARS = 200


def _is_record_shaped(rows: list[dict]) -> bool:
    """
    True if a JSON list looks like records with short field values (median length under the limit), not long prose.
    """
    for key in {k for r in rows for k in r}:
        values = sorted(len(r[key]) for r in rows if r.get(key))
        if values and values[len(values) // 2] > _JSON_MAX_VALUE_CHARS:
            return False
    return True

def _records_to_sections(rows: list[dict]) -> str:
    """
    One markdown section per record: heading, url, body.

    _parse_blocks already turns '## heading' into the section stack, so the
    page title reaches chunk metadata and the citation label without any
    special casing, and the body is chunked by the normal prose path.
    """
    out = []
    for row in rows:
        title = next((row[k] for k in _JSON_TITLE_KEYS if row.get(k)), "")
        url = next((row[k] for k in _JSON_URL_KEYS if row.get(k)), "")
        body = "\n\n".join(
            f"{k}: {v}" if len(v) < 120 else v
            for k, v in row.items()
            if v and k not in _JSON_TITLE_KEYS and k not in _JSON_URL_KEYS
        )
        if not body:
            continue
        head = f"## {title}" if title else "##"
        out.append(f"{head}\n{url}\n\n{body}" if url else f"{head}\n\n{body}")
    return "\n\n".join(out)


def _flatten_record(record: dict) -> dict:
    """One level of nesting is normal in scraped JSON ('metadata': {...})."""
    out: dict[str, str] = {}
    for key, value in record.items():
        if key in _JSON_DROP:
            continue
        name = _JSON_RENAME.get(key, key)
        if isinstance(value, dict):
            for k, v in _flatten_record(value).items():
                out.setdefault(k, v)
        elif isinstance(value, (list, tuple)):
            joined = ", ".join(str(v) for v in value if v not in (None, ""))
            if joined:
                out[name] = " ".join(joined.split()).replace("|", "/")
        elif value not in (None, "", []):
            # Values carry stray newlines ('+302610996492\n') and the odd
            # pipe. Both break the row, neither means anything here.
            text = " ".join(str(value).split()).replace("|", "/")
            if text:
                out[name] = text
    return out


def _records_to_table(rows: list[dict]) -> str:
    """One markdown table over the union of the records' keys."""
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    if not columns or len(columns) > _JSON_MAX_COLUMNS:
        return ""

    lead = [c for c in _JSON_LEAD if c in columns]
    columns = lead + [c for c in columns if c not in lead]

    header = "| " + " | ".join(columns) + " |"
    sep = "|" + "|".join("---" for _ in columns) + "|"
    body = ["| " + " | ".join(row.get(c, "") for c in columns) + " |"
            for row in rows]
    return "\n".join([header, sep, *body])


def render_json_records(data) -> str:
    """
    Render a list of objects as a markdown table, or "" if it is not
    record-shaped and should fall back to a plain dump.
    """
    if isinstance(data, dict):
        # {"items": [...]} and friends: use the one list-of-objects value.
        lists = [v for v in data.values()
                 if isinstance(v, list) and v and isinstance(v[0], dict)]
        data = lists[0] if len(lists) == 1 else [data]
    if not isinstance(data, list):
        return ""

    rows = [_flatten_record(r) for r in data if isinstance(r, dict)]
    rows = [r for r in rows if r]
    if len(rows) < 2:
        return ""
    if _is_record_shaped(rows):
        return _records_to_table(rows)
    return _records_to_sections(rows)


def _read_json(path: Path) -> str:
    """
    Text of a JSON file: record lists rendered as readable blocks, otherwise the raw text.
    """
    raw = _decode(path.read_bytes())
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    rendered = render_json_records(data)
    if rendered:
        return rendered
    return json.dumps(data, indent=2, ensure_ascii=False)


def _read_jsonl(path: Path) -> str:
    """
    Text of a JSON Lines file: valid lines rendered as records, invalid lines kept as text.
    """
    records, lines = [], []
    for line in _decode(path.read_bytes()).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            lines.append(line)
            continue
        records.append(parsed)
        lines.append(json.dumps(parsed, ensure_ascii=False))

    if records and len(records) == len(lines):
        rendered = render_json_records(records)
        if rendered:
            return rendered
    return "\n".join(lines)

def _decode(raw:bytes) -> str:
    """
    Decode bytes trying each encoding in ``_ENCODINGS`` in order; UTF-8 with
    replacement characters as the last resort.
    """
    for enc in _ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError: continue
    return raw.decode('utf-8', errors = 'replace')

def _tidy(text:str) -> str:
    """
    Normalise newlines and spaces, strip each line, and collapse 3+ newlines into one blank line.
    """
    text = text.replace('\r\n', '\n').replace('\r','\n')
    text = re.sub(r"[ \t\f\v\u00a0]+", " ", text)
    text = '\n'.join(line.strip() for line in text.split('\n'))
    text = re.sub(r"\n{3,}", '\n\n', text)
    return text.strip()

def _localname(tag:str) -> str:
    """XML tag name without its '{namespace}' prefix."""
    return tag.rpartition("}")[2]

def _ooxml_text(xml_bytes: bytes) -> str:
    """
    Pull readable text out of an OOXML part (word/document.xml,
    ppt/slides/slideN.xml, ...). .iter() walks in document order, so we can
    rebuild paragraph breaks by watching for block-level tags.
    """

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ExtractionError(f'malformed OOXML part: {exc}') from exc

    out: list[str] = []
    for el in root.iter():
        name = _localname(el.tag)
        if name == 't': out.append(el.text or "")
        elif name == 'tab': out.append('\t')
        elif name in ('br', 'cr', 'p'): out.append('\n')
    return _tidy("".join(out))

class _HTMLText(HTMLParser):
    """
    HTMLParser that keeps visible text, drops script/style/head, and starts a new line at block elements.
    """
    _DROP = {"script", "style", "head", "noscript", "svg", 'template'}
    _VOID = {'meta', 'link', 'br', 'hr', 'img', 'input', 'source', 'area', 'col'}
    _BLOCK = {"p", "br", "div", "li", "tr", "section", "article", "header",
              "footer", "blockquote", "pre", "hr", "table",
              "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        """Start with no text collected and no muted (dropped) element open."""
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._muted = 0

    def handle_starttag(self, tag, attrs):
        """Mute text inside dropped tags; break the line at block tags."""
        if tag in self._DROP: self._muted +=1
        elif tag in self._BLOCK: self._parts.append('\n')

    def handle_startendtag(self, tag, attrs):
        """Break the line at self-closing block tags such as <br/>."""
        if tag in self._BLOCK: self._parts.append('\n')

    def handle_endtag(self, tag):
        """Close a muted section, or break the line after a block tag."""
        if tag in self._DROP: self._muted = max(0, self._muted - 1)
        elif tag in self._BLOCK: self._parts.append('\n')

    def handle_data(self, data):
        """Keep text unless inside a dropped tag."""
        if not self._muted: self._parts.append(data)

    def result(self) -> str:
        """The collected text, tidied."""
        return _tidy("".join(self._parts))

def _html_to_text(raw: bytes | str) -> str:
    """Visible text of an HTML document (bytes are decoded first)."""
    parser = _HTMLText()
    parser.feed(raw if isinstance(raw, str) else _decode(raw))
    parser.close()
    return parser.result()

def _slide_sort_key(name:str) -> tuple[int,str]:
    """Sort key that orders slide files by their number (slide2 before slide10)."""
    m = re.search(r"(\d+)", Path(name).stem)
    return (int(m.group(1)) if m else 0, name)

def _read_plain(path: Path) -> str:
    """Text of a plain-text file, with its encoding detected."""
    return _decode(path.read_bytes())

def _read_delimited(path: Path, delimiter: str = ',') -> str:
    """Text of a CSV-like file: one line per non-empty row, cells joined by tabs."""
    text = _decode(path.read_bytes())
    rows = csv.reader(io.StringIO(text), delimiter=delimiter)
    return '\n'.join('\t'.join(c.strip() for c in row) for row in rows if any(row))

def _read_tsv(path: Path) -> str:
    """Text of a tab-separated file."""
    return _read_delimited(path, '\t')


def _read_html(path:Path) -> str:
    """Visible text of an HTML file."""
    return _html_to_text(path.read_bytes())

def _read_xml(path:Path) -> str:
    """
    Text content of every XML element; falls back to HTML parsing if the XML is malformed.
    """
    try:
        root = ET.fromstring(path.read_bytes())
    except ET.ParseError:
        return _html_to_text(path.read_bytes())
    parts = []
    for el in root.iter():
        for chunk in (el.text, el.tail):
            if chunk and chunk.strip():
                parts.append(chunk.strip())
    return _tidy('\n'.join(parts))

def _read_docx(path:Path) -> str:
    """Text of a .docx: the body followed by headers and footers."""
    with zipfile.ZipFile(path) as z:
        parts = ['word/document.xml']
        parts += sorted(n for n in z.namelist() if re.fullmatch(r'word/(header|footer)\d*\.xml', n))
        chunks = [_ooxml_text(z.read(p)) for p in parts if p in z.namelist()]
    return _tidy('\n\n'.join(c for c in chunks if c))

def _read_pptx(path: Path) -> str:
    """Text of a .pptx: each slide in order, with its speaker notes."""
    with zipfile.ZipFile(path) as z:
        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key = _slide_sort_key)
        notes = {n for n in z.namelist() if re.fullmatch(r'ppt/notesSlides/notesSlide\d+\.xml', n)}
        out = []
        for i, slide in enumerate(slides, 1):
            body = _ooxml_text(z.read(slide))
            note_name = f'ppt/notesSlides/notesSlide{i}.xml'
            if note_name in notes:
                note = _ooxml_text(z.read(note_name))
                if note: body += f'\n[notes] {note}'
            out.append(f"## Slide {i}\n{body}")
    return _tidy('\n\n'.join(out))

def _require(module:str, package:str):
    """
    Import an optional dependency, or raise MissingDependency telling how to install it.
    """
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise MissingDependency(
            f"{package} is required to read this file type. Install it with: pip install {package}"
        ) from exc

def _read_xlsx(path: Path) -> str:
    """
    Text of an .xlsx: every sheet, one tab-separated line per non-empty row (cached values, not formulas).
    """
    load_workbook = _require('openpyxl', 'openpyxl').load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        out = []
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only = True):
                if row is None or all(c is None for c in row): continue
                rows.append('\t'.join("" if c is None else str(c) for c in row))
            if rows: out.append(f"## Sheet: {ws.title}\n" + '\n'.join(rows))
        return "\n\n".join(out)
    finally: wb.close()

# ---------------------------- PDF ----------------------------------------
# pypdf reads a PDF's text in the order the drawing operators happen to appear,
# which interleaves columns and shreds tables. The layout engine below works
# from word bounding boxes instead: it finds vertical gutters, splits the page
# into columns, and pulls ruled tables out separately.

def _cluster_lines(words, y_tol: float = 3.0) -> list[dict]:
    """
    Group words sharing a baseline into line records with a bounding box.

    Words on the same baseline are only joined if they are also horizontally
    adjacent. Without that second test, the last word of the left column and
    the first word of the right column merge into one line, every line then
    spans the full page, and the gutter becomes invisible to the detector
    below. The gap threshold scales with font size, so it stays well above
    normal (even justified) word spacing and well below a real gutter.
    """

    if not words: return []
    heights = sorted(w['bottom'] - w['top'] for w in words)
    median_h = heights[len(heights) // 2] or 10.0
    gap_tol = max(2.2 * median_h, 10.0)

    lines: list[dict] = []
    for w in sorted(words, key=lambda w: (round(w['top'], 1), w['x0'])):
        if (lines and abs(w['top'] - lines[-1]['top']) <= y_tol and w['x0'] - lines[-1]['x1'] <= gap_tol):
            ln = lines[-1]
            ln['words'].append(w)
            ln['x0'] = min(ln['x0'], w['x0'])
            ln['x1'] = max(ln['x1'], w['x1'])
            ln['bottom'] = max(ln['bottom'], w['bottom'])
        else: lines.append({'top': w['top'], 'bottom': w['bottom'], 'x0':w['x0'], 'x1':w['x1'], 'words': [w]})

    for ln in lines:
        ln['text'] = ' '.join(w['text'] for w in sorted(ln['words'], key=lambda w: w['x0']))
        ln['kind'] = 'text'
        del ln['words']
    return lines

def _find_gutters(lines, page_width: float, bins: int = 240, straddle_ratio: float = 0.1, min_gap_ratio: float = 0.03) -> list[tuple[float, float]]:
    """
    Locate vertical whitespace channels that run the height of the page.

    Each line's x-span is projected onto a histogram; a gutter is a run of
    bins almost nothing crosses. Two refinements make this survive real
    documents:

    1. Lines much wider than the median are dropped before projecting.
       A full-width title or abstract sitting above a two-column body would
       otherwise paint straight over the gutter and hide it.
    2. A small number of crossings is still tolerated, for stray wide
       elements that survive step 1.

    Page margins are never reported, because they touch the histogram edges.
    """

    if len(lines) < 8 or page_width <= 0: return []
    widths = sorted(ln['x1'] - ln['x0'] for ln in lines)
    median_w = widths[len(widths) // 2] or page_width
    body = [ln for ln in lines if (ln['x1'] - ln['x0']) <= 1.6 * median_w]
    if len(body) < 8: return []

    bin_w = page_width / bins
    counts = [0] * bins
    for ln in body:
        a = max(0, min(bins - 1, int(ln['x0'] / bin_w)))
        b = max(0, min(bins - 1, int(ln['x1'] / bin_w)))
        for i in range(a, b + 1): counts[i] += 1

    threshold = max(1, int(len(body) * straddle_ratio))
    min_gap = max(2, int(min_gap_ratio * bins))

    gutters, i = [], 0
    while i < bins:
        if counts[i] >= threshold:
            i+=1
            continue
        j = i
        while j < bins and counts[j] < threshold: j+=1
        if i > 0 and j < bins and (j-i) >= min_gap: gutters.append((i * bin_w, j * bin_w))
        i = j
    return gutters

def _columns_from_gutters(gutters, page_width) -> list[tuple[float, float]]:
    """
    Turn the empty vertical gutters of a page into (x0, x1) column ranges spanning the page width.
    """
    cols, prev = [], 0.0
    for g0, g1 in gutters:
        cols.append((prev, g0))
        prev = g1
    cols.append((prev, page_width))
    return cols

def _assign_columns(elements, columns) -> bool:
    """
    Tag each element with a column index, or -1 if it spans a gutter.
    Returns False if the split looks bogus and the page should be read
    as a single column.
    """

    if len(columns) < 2: return False
    centers = [ (a + b) / 2 for a,b in zip([c[1] for c in columns[:-1]], [c[0] for c in columns[1:]])]
    per_col = [0] * len(columns)
    straddling = 0
    for el in elements:
        spans = any(el['x0'] < c - 1 and el['x1'] > c + 1 for c in centers)
        if spans:
            el['col'] = -1
            straddling += 1
        else:
            mid = (el['x0'] + el['x1']) / 2
            idx = 0
            for k, (a, b) in enumerate(columns):
                if a <= mid <= b:
                    idx = k
                    break
            el['col'] = idx
            per_col[idx] += 1

    total = max(1, len(elements))
    if min(per_col) < 0.12 * total or straddling > 0.4 * total: return False

    # Anything sitting above the point where two columns first coexist is not
    # really column content - it's the tail of a full-width block (the last,
    # short line of an abstract, say) that happened to be narrow enough to
    # clear the gutter. Only the region above is corrected: below the columns,
    # one side often simply runs longer than the other, and reclassifying
    # those lines would eject them from their column's reading order.

    tops = [min((e['top'] for e in elements if e['col'] == k), default=None) for k in range(len(columns))]
    known = [t for t in tops if t is not None]
    if len(known) >= 2:
        first_multi = max(known)
        for el in elements:
            if el['col'] >= 0 and el['bottom'] <= first_multi: el['col'] = -1
    return True

# --------------------------- merged table rows ----------------------------
# A single visual table row can hold several records stacked on top of each
# other, with the short columns acting as parallel arrays:
#
#   8/9/2026  ΤΡΙΤΗ  9-12   ΗΛ5    ΛΕΙΤΟΥΡΓΙΚΑ ΣΥΣΤΗΜΑΤΑ    ΦΕΙΔΑΣ
#                    18-21  ΚΥΠΕΣ  ΕΙΣΑΓΩΓΗ ΣΤΑ ΚΥΒΕΡΝΟ...  ΚΩΝΣΤΑΝΤΟΠΟΥΛΟΣ
#
# pdfplumber returns that as ONE row whose cells contain newlines, so the
# pairing between time, room, course and examiner is lost: every course in the
# row appears to be sat at every time in every room.
#
# Splitting on newlines does not recover it, because long cells wrap: a course
# title can occupy two lines while its row occupies one. The only reliable
# signal is vertical position, which is why this works from word coordinates
# rather than from the extracted cell strings.
#
# The rule: within a row, a visual line starts a NEW record when it puts text
# in both the widest column (the one that wraps -- the title/description) and
# in at least one narrow column (the ones that never wrap -- time, room, id).
# Any other line is a continuation of the record above it.

_ATOMIC_MAX_WORDS = 3   # a column whose lines never exceed this never wraps

_VALUE_CELL_RE = re.compile(
    r"^\d{1,2}(?::\d{2})?\s*[-–—]\s*\d{1,2}(?::\d{2})?$"      # 12-15, 9:30-12
    r"|^\d{1,2}\s*[/.\-]\s*\d{1,2}(?:\s*[/.\-]\s*\d{2,4})?$"  # 28/8/2026
    r"|^[Α-ΩA-Z][Α-ΩA-Z0-9./&]{1,9}$"                          # ΗΛ5, Α.Φ.Ε., ΚΥΠΕΣ
)

def _words_in(words, bbox, pad: float = 1.0) -> list[dict]:
    """Words whose centre lies inside a bounding box (with a small padding)."""
    x0, top, x1, bottom = bbox
    out = []
    for w in words:
        cx = (w['x0'] + w['x1']) / 2
        cy = (w['top'] + w['bottom']) / 2
        if x0 - pad <= cx <= x1 + pad and top - pad <= cy <= bottom + pad:
            out.append(w)
    return out


def _row_line_cells(words, cells, y_tol: float = 3.0) -> list[list[list[str]]]:
    """Words grouped by visual line, then by cell: ``result[line][column]`` is a list of word strings."""
    lefts = sorted(c[0] for c in cells)
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: (round(w['top'], 1), w['x0'])):
        if lines and abs(w['top'] - lines[-1]['top']) <= y_tol:
            line = lines[-1]
        else:
            line = {'top': w['top'], 'cells': [[] for _ in lefts]}
            lines.append(line)
        centre = (w['x0'] + w['x1']) / 2
        index = 0
        for k, left in enumerate(lefts):
            if centre >= left - 1: index = k
        line['cells'][index].append(w['text'])
    return [ln['cells'] for ln in lines]


# def _split_merged_row(words, cells) -> list[list[str]] | None:
#     """
#     Split one table row into several, or None if it holds a single record.

#     Blank cells in a continuation record inherit the value above them, which is
#     how these tables express "same date"/"same time" -- see the 21/9 row of the
#     2nd-semester table, where the second exam gives a room and a course but no
#     time because it shares the one above.
#     """
#     lines = _row_line_cells(words, cells)
#     if len(lines) < 2: return None

#     count = len(cells)
#     widths = [max((len(ln[k]) for ln in lines), default=0) for k in range(count)]
#     filled = [k for k in range(count) if any(ln[k] for ln in lines)]
#     if len(filled) < 2: return None

#     primary = max(filled, key=lambda k: widths[k])
#     if widths[primary] <= _ATOMIC_MAX_WORDS: return None
#     atomic = [k for k in filled if k != primary and widths[k] <= _ATOMIC_MAX_WORDS]
#     if not atomic: return None

#     groups: list[list[list[str]]] = []
#     for line in lines:
#         starts = bool(line[primary]) and any(line[k] for k in atomic)
#         if not groups or starts:
#             groups.append([[] for _ in range(count)])
#         for k in range(count):
#             groups[-1][k].extend(line[k])

#     if len(groups) < 2: return None

#     rows: list[list[str]] = []
#     for group in groups:
#         row = [' '.join(cell).strip() for cell in group]
#         if not row[primary]:
#             # A record with no title is not a record -- the split was wrong.
#             return None
#         if rows:
#             for k in range(count):
#                 if k != primary and not row[k]: row[k] = rows[-1][k]
#         rows.append(row)
#     return rows

def _split_merged_row(words, cells) -> list[list[str]] | None:
    """
    Split one table row into several, or None if it holds a single record.

    Blank cells in a continuation record inherit the value above them, which is
    how these tables express "same date"/"same time" -- see the 21/9 row of the
    2nd-semester table, where the second exam gives a room and a course but no
    time because it shares the one above.
    """
    lines = _row_line_cells(words, cells)
    if len(lines) < 2: return None

    count = len(cells)
    widths = [max((len(ln[k]) for ln in lines), default=0) for k in range(count)]
    filled = [k for k in range(count) if any(ln[k] for ln in lines)]
    if len(filled) < 2: return None

    primary = max(filled, key=lambda k: widths[k])
    atomic = [k for k in filled if k != primary and widths[k] <= _ATOMIC_MAX_WORDS]
    if not atomic: return None

    # FIX: this used to `return None` when widths[primary] <= _ATOMIC_MAX_WORDS,
    # on the theory that a row holds several records only if its title column
    # wrapped. Wrong test: a stacked row whose course names are all short
    # ("ΨΗΦΙΑΚΗ ΕΠΕΞΕΡΓΑΣΙΑ ΣΗΜΑΤΩΝ" / "ΒΑΣΕΙΣ ΔΕΔΟΜΕΝΩΝ", 3 and 2 words) never
    # wraps, so the 9/9 row merged two exams into one record carrying two times,
    # two rooms and two courses in the same cells.
    #
    # When nothing wrapped, every visual line IS a record, which the `starts`
    # test below already recognises. The protection against splitting a wrapped
    # title is that a continuation line has no atomic text, so it cannot open a
    # group -- that test does the real work, and it never needed this one.

    groups: list[list[list[str]]] = []
    for line in lines:
        starts = bool(line[primary]) and any(line[k] for k in atomic)
        if not groups or starts:
            groups.append([[] for _ in range(count)])
        for k in range(count):
            groups[-1][k].extend(line[k])

    if len(groups) < 2: return None

    raw = [[' '.join(cell).strip() for cell in group] for group in groups]

    # Real stacked records differ in at least one narrow column -- a different
    # time, or a different room. Two groups with identical atomic cells mean the
    # split was wrong, so decline rather than invent a second exam.
    if not any(
        len({r[k] for r in raw}) > 1
        and all(_VALUE_CELL_RE.match(r[k]) for r in raw if r[k])
        for k in atomic
    ):
        return None

    rows: list[list[str]] = []
    for row in raw:
        if not row[primary]:
            # A record with no title is not a record -- the split was wrong.
            return None
        if rows:
            for k in range(count):
                if k != primary and not row[k]: row[k] = rows[-1][k]
        rows.append(row)
    return rows



def _nested_in(inner, outer, tol: float = 1.0) -> bool:
    """Is `inner`'s row box contained in `outer`'s?"""
    if not inner or not outer:
        return False
    return (inner[1] >= outer[1] - tol and inner[3] <= outer[3] + tol
            and inner[0] >= outer[0] - tol)


def _expand_merged_rows(words, table, kept, rows) -> list[list[str]]:
    """
    Replace each merged grid row with the records stacked inside it.

    FIX: a row whose leading cell is merged across several printed lines has a
    bbox that *covers* the following grid rows. The finder returns those rows
    separately as well, with the merged columns blank. The old code split the
    parent into its records AND then emitted each nested row again -- so every
    stacked exam appeared twice, the second copy stripped of the date and
    weekday it had inherited. On the 8th-semester page that was 15 of 38 rows
    with no date_iso at all, which is why a date or weekday filter could not
    enumerate that semester.

    A parent only consumes its nested rows when the split actually succeeded.
    If _split_merged_row declines, the nested rows are the only record of that
    content and are emitted unchanged.
    """
    if len(rows) != len(kept): return rows

    bbox_at: dict[int, tuple] = {}
    for index in kept:
        try: bbox_at[index] = tuple(float(v) for v in table.rows[index].bbox)
        except Exception: bbox_at[index] = None

    out: list[list[str]] = []
    consumed: set[int] = set()

    for cells_text, index in zip(rows, kept):
        if index in consumed:
            continue
        try:
            row = table.rows[index]
            boxes = [c for c in row.cells if c]
        except Exception:
            out.append(cells_text)
            continue
        if len(boxes) != len(cells_text) or len(cells_text) < 3:
            out.append(cells_text)
            continue
        try:
            pieces = _split_merged_row(_words_in(words, row.bbox), boxes)
        except Exception:
            logger.debug('merged-row split failed', exc_info=True)
            pieces = None

        if not pieces:
            out.append(cells_text)
            continue

        out.extend(pieces)
        parent = bbox_at.get(index)
        for other in kept:
            if other != index and _nested_in(bbox_at.get(other), parent):
                consumed.add(other)
    return out

# --------------------------------------------------------------------------

def _coalesce_headerless(rows: list[list[str]]) -> list[list[str]]:
    """
    Fold a column with no header into the named column on its left.

    A header cell that spans several printed columns is returned by the finder
    on the leftmost one only; the rest carry an empty header while their body
    cells hold real values. The 8th-semester schedule prints ΩΡΑ across three
    columns, so '12-15' lands under '' and never resolves to the `time` role --
    the exam is indexed with no time_start.

    Only merged when the pair never both hold a value, so nothing can collide
    and no data is lost. A table whose header row is genuinely blank is left
    alone: there is no named column to merge into.
    """
    if len(rows) < 2:
        return rows
    header, body = rows[0], rows[1:]
    width = len(header)

    keep = list(range(width))
    for k in range(width - 1, 0, -1):
        if header[k].strip():
            continue
        left = k - 1
        while left > 0 and left not in keep:
            left -= 1
        if not header[left].strip():
            continue
        if any(r[k].strip() and r[left].strip() for r in body):
            continue                      # would collide -- leave it split
        for r in body:
            if r[k].strip():
                r[left] = r[k]
            r[k] = ''
        keep.remove(k)

    if len(keep) == width:
        return rows
    return [[r[k] for k in keep] for r in rows]


def _forward_fill(rows: list[list[str]]) -> list[list[str]]:
    """
    Carry values down into LEADING blank cells only.

    'Same date as the row above' is expressed by leaving the cell empty. Filling
    stops at the first cell that has its own value, so a row that opens with its
    own date is untouched and a sparse column further right is never invented.
    """
    out: list[list[str]] = []
    for row in rows:
        row = list(row)
        if out:
            for k in range(len(row)):
                if row[k].strip():
                    break
                if k < len(out[-1]):
                    row[k] = out[-1][k]
        out.append(row)
    return out


HARD_BREAK = "\u2028"

# A visual line that stops this far short of its cell's right edge did not run
# out of room -- it ended. Points, at pdfplumber's default resolution.
# A break is called only when the space left on the previous line clearly
# exceeded what the next word needed. Geometry cannot separate every case --
# two short alias titles in a wide column look exactly like a wrap -- so the
# margin is set where there are no false splits left. A missed alias leaves a
# fused string, which is what happens today; a false split invents a course.
_BREAK_MARGIN = 25.0
_SPACE_WIDTH = 3.0


def _visual_lines(words, y_tol: float = 3.0) -> list[list[dict]]:
    """
    Group words into visual lines by their top coordinate (within ``y_tol``), left to right.
    """
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w['top'], 1), w['x0'])):
        if lines and abs(w['top'] - lines[-1][0]['top']) <= y_tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return lines


def _mark_cell(words, text: str, box) -> str:
    """
    Distinguish a wrapped line from a genuinely separate one inside one cell.

    A cell holding two course names ('ΨΗΦΙΑΚΑ ΚΥΚΛΩΜΑΤΑ & ΣΥΣΤΗΜΑΤΑ' /
    'ΨΗΦΙΑΚΗ ΛΟΓΙΚΗ ΣΧΕΔΙΑΣΗ' -- the same exam under two curricula) and a cell
    holding one wrapped title are both just newlines in the extracted string,
    so joining on whitespace fuses two names into a run-on that matches neither.

    Text length cannot tell them apart; geometry can. A wrapped line reaches its
    cell's right edge by definition, so the break AFTER a line that stops well
    short of the edge is a real separator. Marked breaks become ' / ', which is
    already how this document writes aliases that fit on one line
    ('ΕΦΑΡΜΟΣΜΕΝΗ ΦΥΣΙΚΗ/ΦΥΣΙΚΗ ΙΙ Π.Π.Σ.').
    """
    parts = str(text).split("\n")
    if len(parts) < 2:
        return text
    lines = _visual_lines(_words_in(words, box))
    if len(lines) != len(parts):
        return text                      # cannot align them; change nothing

    right = float(box[2])
    out = parts[0]
    for i in range(1, len(parts)):
        previous, following = lines[i - 1], lines[i]
        ends_at = max(w['x1'] for w in previous)

        # A line that ends on a conjunction or a slash is mid-phrase whatever
        # the geometry says.
        trailing = previous[-1]['text'].rstrip()
        if trailing.endswith(('&', '/', ',', '-', '–')):
            out += " " + parts[i]
            continue

        # Did the next line's first word have room on this one? Comparing the
        # gap to a fixed slack was not enough: a line ending well short of the
        # edge has still wrapped if the word that follows is long. Measuring
        # that word's own width answers the question the layout actually asked.
        head = following[0]
        needed = (head['x1'] - head['x0']) + _SPACE_WIDTH
        room_left = right - ends_at

        out += (HARD_BREAK if room_left - needed >= _BREAK_MARGIN else " ") + parts[i]
    return out


def _mark_hard_breaks(words, table, kept, rows) -> list[list[str]]:
    """
    Mark the line breaks inside each table cell with HARD_BREAK, so merged rows can be split later.
    """
    out: list[list[str]] = []
    for cells_text, index in zip(rows, kept):
        try:
            boxes = [c for c in table.rows[index].cells if c]
        except Exception:
            out.append(cells_text)
            continue
        if len(boxes) != len(cells_text):
            out.append(cells_text)
            continue
        out.append([
            _mark_cell(words, c, b) if c else c
            for c, b in zip(cells_text, boxes)
        ])
    return out


def _flatten_cell(value: str) -> str:
    """Single-line form of a cell: whitespace collapsed, hard breaks shown as ' / '."""
    pieces = [" ".join(p.split()) for p in str(value).split(HARD_BREAK)]
    return " / ".join(p for p in pieces if p)


def _render_table(rows) -> str:
    """Turn a pdfplumber table (list of rows of cells) into a markdown table."""
    clean = []
    for row in rows or []:
        cells = ['' if c is None else _flatten_cell(str(c)) for c in row]
        if any(cells): clean.append(cells)
    if len(clean) < 2: return ""
    width = max(len(r) for r in clean)
    clean = [r + [''] * (width - len(r)) for r in clean]
    if width < 2: return ""
    clean = _coalesce_headerless(clean)
    clean = [clean[0]] + _forward_fill(clean[1:])
    width = len(clean[0])
    body = ["| " + ' | '.join(clean[0]) + " |",
            "|" + "|".join(['---'] * width) + "|"]
    body += ['| ' + " | ".join(r) + " |" for r in clean[1:]]
    return '\n'.join(body)

def _select_table_rows(raw, borderless: bool):
    """
    Return (rows, kept_indices) - the usable rows plus their positions in the
    finder's original row list, so the caller can shrink the table's bounding
    box to only the rows it actually kept.

    Empty spacer rows are always dropped. For borderless tables the finder
    also tends to annex a heading or caption sitting just above or below the
    grid; those rows have a different number of filled cells than the body,
    so they are trimmed from the top and bottom - never from the middle.
    """
    keep = [i for i, r in enumerate(raw or [])
            if any(c is not None and str(c).strip() for c in r)]
    rows = [raw[i] for i in keep]
    if not borderless or len(rows) < 3: return rows, keep

    counts = [sum(1 for c in r if c and str(c).strip()) for r in rows]
    modal = max(set(counts), key = lambda v: (counts.count(v), v))
    start, end = 0, len(rows)
    while start < end - 1 and counts[start] != modal: start += 1
    while end - 1 > start and counts[end - 1] != modal: end -= 1
    return rows[start:end], keep[start:end]

def _table_is_plausible(rows) -> bool:
    """Guard against the borderless-table finder turning prose into a grid."""
    if not rows or len(rows) < 2: return False
    width = max(len(r) for r in rows)
    if width < 2: return False
    cells = [c for r in rows for c in r]
    filled = sum(1 for c in cells if c and str(c).strip())
    return filled >= 0.5*len(cells)

def _extract_page(page, table_strategy: str | None, split_merged_rows: bool = True) -> str:
    """
    Text of one PDF page, keeping its layout readable.

    Tables (found with ``table_strategy``) are emitted as tab-separated rows in
    position; the remaining words are grouped into lines and text columns, and
    each column is emitted top to bottom.
    """
    page_width = float(page.width or 0)
    elements: list[dict] = []
    table_boxes: list[tuple[float, float, float, float]] = []

    # Words are needed by the merged-row splitter as well as by the line
    # clusterer, so they are read once, up front.
    try:
        words = page.extract_words(use_text_flow = False, keep_blank_chars = False)
    except Exception: words = []

    if table_strategy:
        settings_list = []
        if table_strategy in ('lines', 'auto'):
            settings_list.append({'vertical_strategy': 'lines', 'horizontal_strategy': 'lines'})
        if table_strategy in ('text', 'auto'):
            settings_list.append({'vertical_strategy': 'text', 'horizontal_strategy': 'text'})
        for settings in settings_list:
            borderless = settings['vertical_strategy'] == 'text'
            try: found = page.find_tables(table_settings = settings)
            except Exception: continue
            for tbl in found:
                bbox = tuple(float(v) for v in tbl.bbox)
                if any(not (bbox[2] < b[0] or bbox[0] > b[2] or bbox[3] < b[1] or bbox[1] > b[3]) for b in table_boxes): continue
                try: rows, kept = _select_table_rows(tbl.extract(), borderless)
                except Exception: continue
                if not _table_is_plausible(rows): continue
                if words:
                    rows = _mark_hard_breaks(words, tbl, kept, rows)
                if split_merged_rows and words:
                    rows = _expand_merged_rows(words, tbl, kept, rows)
                rendered = _render_table(rows)
                if not rendered: continue
                try:
                    boxes = [tbl.rows[i].bbox for i in kept]
                    bbox = (bbox[0], min(b[1] for b in boxes), bbox[2], max(b[3] for b in boxes))
                except Exception: pass
                table_boxes.append(bbox)
                elements.append({'x0': bbox[0], 'top': bbox[1], 'x1': bbox[2], 'bottom': bbox[3], 'text': rendered, 'kind': 'table'})
            if table_boxes and table_strategy == 'auto': break

    def _in_table(w) -> bool:
        """True if the word's centre lies inside one of the page's tables."""
        cx, cy = (w['x0'] + w['x1']) /2, (w['top'] + w['bottom']) / 2
        return any(b[0] - 1 <= cx <= b[2] + 1 and b[1] - 1 <= cy <= b[3] + 1 for b in table_boxes)

    elements.extend(_cluster_lines([w for w in words if not _in_table(w)]))

    if not elements: return ""

    ##### Column Layout
    lines_only = [e for e in elements if e['kind'] == 'text']
    gutters = _find_gutters(lines_only, page_width)
    columns = _columns_from_gutters(gutters, page_width)
    multi_col = _assign_columns(elements, columns) if gutters else False
    if not multi_col:
        for el in elements: el['col'] = 0

    # --- reading order -------------------------------------------------
    # Walk down the page. Full-width elements (titles, wide figures) close
    # off the current multi-column zone, so a paper reads title -> left
    # column -> right column rather than zig-zagging across the gutter.

    elements.sort(key = lambda e: (e['top'], e['x0']))
    out: list[str] = []
    zone: list[dict] = []
    span: list[str] = []

    def _flush_span() -> None:
        """Emit the collected full-width lines as one block."""
        if span:
            out.append('\n'.join(span))
            span.clear()

    def _flush_zone() -> None:
        """Emit the collected multi-column zone one column at a time."""
        if not zone: return
        for col in sorted({e['col'] for e in zone}):
            chunk = [e['text'] for e in sorted(
                (e for e in zone if e['col'] == col),
                key=lambda e:(e['top'], e['x0'])) if e['text']]
            if chunk: out.append('\n'.join(chunk))
        zone.clear()

    for el in elements:
        if el['col'] == -1:
            _flush_zone()
            if el['kind'] == 'table':
                _flush_span()
                out.append(el['text'])
            elif el['text']:
                span.append(el['text'])
        else:
            _flush_span()
            zone.append(el)

    _flush_zone()
    _flush_span()
    return '\n\n'.join(out).strip()

def extract_pdf(path, layout: bool = True, tables: str | None = 'lines', pages: slice | None = None, page_markers: bool = True, split_merged_rows: bool = True) -> str:
    """
    Layout-aware text of a PDF.

    Args:
        path:         The PDF.
        layout:       False uses the simple pypdf reader instead.
        tables:       pdfplumber table strategy ('lines', ...) or None for no
                      table detection.
        pages:        Optional slice of pages to read.
        page_markers: Insert a marker line at the start of every page.
    """
    p = Path(path)
    if not layout: return _read_pdf_simple(p, page_markers)
    chunks = []
    pdfplumber = _require('pdfplumber', 'pdfplumber')
    with pdfplumber.open(str(p)) as pdf:
        selected = pdf.pages[pages] if pages is not None else pdf.pages
        for page in selected:
            try: text = _extract_page(page, tables, split_merged_rows)
            except Exception:
                logger.warning('Layout extraction failed on page %s of %s', page.page_number, p.name, exc_info=True)
                text = ""
            finally:
                try:
                    page.flush_cache()
                    page.get_textmap.cache_clear()
                except Exception: pass
            if text.strip():
                head = f'[page {page.page_number}]\n' if page_markers else ""
                chunks.append(head + text)
    return "\n\n".join(chunks)

def _read_pdf_simple(path: Path, page_markers: bool = True) -> str:
    """Plain text of a PDF with pypdf (tries an empty password on encrypted files)."""
    PdfReader = _require('pypdf', 'pypdf').PdfReader
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try: reader.decrypt('')
        except Exception as exc: raise ExtractionError("PDF is password protected") from exc

    pages = []
    for i, page in enumerate(reader.pages, 1):
        try: text = page.extract_text() or ""
        except Exception: text = ""
        if text.strip(): pages.append((f"[page {i}]\n" if page_markers else "") + _tidy(text))

    return '\n\n'.join(pages)

def pdf_needs_ocr(path, sample: int = 3) -> bool:
    """
    True if the first few pages carry no text layer - i.e. it's a scan and
    you need OCR, not a parser. Cheap check worth running before a batch job.
    """

    PdfReader = _require('pypdf', 'pypdf').PdfReader
    reader = PdfReader(str(path))
    for page in reader.pages[:sample]:
        try:
            if (page.extract_text() or "").strip(): return False
        except Exception: continue
    return True

def _read_pdf(path: Path) -> str:
    """Text of a PDF file (see ``extract_pdf``)."""
    return extract_pdf(path)

def _read_rtf(path: Path) -> str:
    """Plain text of an RTF file."""
    return _tidy(_require('striprtf.striprtf', 'striprtf').rtf_to_text(_decode(path.read_bytes()), errors = 'ignore'))

def _read_epub(path: Path) -> str:
    """Text of an EPUB: its HTML content files in reading (spine) order."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        opf_path = None
        if "META-INF/container.xml" in names:
            root = ET.fromstring(z.read('META-INF/container.xml'))
            for el in root.iter():
                if _localname(el.tag) == 'rootfile':
                    opf_path = el.get('full-path')
                    break

        docs: list[str] = []
        if opf_path and opf_path in names:
            opf = ET.fromstring(z.read(opf_path))
            base = str(Path(opf_path).parent)
            manifest, spine = {}, []
            for el in opf.iter():
                tag = _localname(el.tag)
                if tag == 'item': manifest[el.get('id')] = el.get('href')
                elif tag == 'itemref': spine.append(el.get('idref'))
            for ref in spine:
                href = manifest.get(ref)
                if not href: continue
                full = str(Path(base) / href) if base != '.' else href
                if full in names: docs.append(full)

        if not docs:
            docs = sorted(n for n in names if n.lower().endswith(('.xhtml', '.html', '.htm')))

        chunks = [_html_to_text(z.read(d)) for d in docs]

    return _tidy('\n\n'.join(c for c in chunks if c))

def _read_ipynb(path:Path) -> str:
    """Text of a notebook: markdown cells as is, code cells fenced."""
    nb = json.loads(_decode(path.read_bytes()))
    out = []
    for cell in nb.get('cells', []):
        src = ''.join(cell.get('source', [])).strip('\n')
        if not src.strip(): continue
        if cell.get('cell_type') == 'code': out.append(_FENCE + "\n" + src + "\n" + _FENCE)
        else: out.append(_tidy(src))
    return '\n\n'.join(out)

_CODE_EXTS = """
 .txt .md .markdown .rst .log .ini .cfg .conf .toml .yaml .yml .env
 .py .js .jsx .ts .tsx .java .c .h .cpp .hpp .cs .go .rs .rb .php .swift
 .kt .scala .sh .bash .zsh .sql .r .m .pl .lua .vim .dockerfile .tex
""".split()

REGISTRY: dict[str, Callable[[Path], str]] = {
    ".csv": _read_delimited,
    ".tsv": _read_tsv,
    ".json": _read_json,
    ".jsonl": _read_jsonl,
    ".ndjson": _read_jsonl,
    ".html": _read_html,
    ".htm": _read_html,
    ".xhtml": _read_html,
    ".xml": _read_xml,
    ".docx": _read_docx,
    ".pptx": _read_pptx,
    ".xlsx": _read_xlsx,
    ".xlsm": _read_xlsx,
    ".pdf": _read_pdf,
    ".rtf": _read_rtf,
    ".epub": _read_epub,
    ".ipynb": _read_ipynb,
}

REGISTRY.update({ext: _read_plain for ext in _CODE_EXTS})

SUPPORTED = frozenset(REGISTRY)

def register(extension: str, reader: Callable[[Path], str]) -> None:
    """Add or replace the reader for a file extension and update SUPPORTED."""
    ext = extension if extension.startswith('.') else '.' + extension
    REGISTRY[ext.lower()] = reader
    globals()["SUPPORTED"] = frozenset(REGISTRY)

def extract(path, fmt: str | None = None, fallback_to_plain: bool = True) -> str:
    """
    Extract the text of a file.

    Args:
        path:              The file.
        fmt:               Force a format (extension) instead of the file's own.
        fallback_to_plain: Read unknown extensions as plain text instead of failing.

    Raises:
        ExtractionError: if the path is not a file, the format is unsupported,
            or the reader fails.
    """
    p = Path(path)
    if not p.is_file(): raise ExtractionError(f'not a file: {p}')
    key = (fmt if fmt else p.suffix).lower()
    if key and not key.startswith('.'): key = '.' + key

    reader = REGISTRY.get(key)
    if reader is None:
        if not fallback_to_plain: raise ExtractionError(f'unsupported extension: {p.suffix}')
        raw = p.read_bytes()
        if b'\x00' in raw[:4096]: raise ExtractionError(f'Looks like a binary file: {p.name}')
        return _tidy(_decode(raw))

    try: return reader(p)
    except (ExtractionError, MissingDependency): raise
    except Exception as exc: raise ExtractionError(f"Failed to parse {p.name}: {exc}") from exc

def extract_bytes(data: bytes, fmt:str | None = None, name:str = 'upload') -> str:
    """
    Extract text from in-memory bytes by writing them to a temporary file with the right extension.
    """
    fmt = fmt or Path(name).suffix
    if not fmt:
        raise ExtractionError('cannot determine a format for %r' % name)
    ext = fmt if fmt.startswith('.') else '.' + fmt
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete = False) as fh:
            fh.write(data)
            tmp = fh.name
        return extract(tmp)
    finally:
        if tmp: Path(tmp).unlink(missing_ok=True)