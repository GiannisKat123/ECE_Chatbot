"""Exam timetables, read from the uniform document model.

What used to be here: ~270 lines, most of them pdfplumber geometry -- word
centres, header-derived column ranges, merged cells coming back as None. All of
that moved into `loader._native_pdf`, where it is the *native backend's*
problem rather than this parser's, and does not exist at all when docling runs.

What is left is the part that is actually about exams: which columns mean what,
how a blank cell inherits from the row above, what a two-part sitting looks
like. The record text, metadata keys and natural_key are unchanged from the
previous version, so an existing index does not have to be rebuilt.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path
from typing import Iterator

from doc_parsing.models import Record
from funcs.rag.normalize import norm_text, slugify

from . import tables
from .docmodel import Doc
from .loader import load
from .tables import Column

log = logging.getLogger(__name__)

GREEK_DAYS = {
    "ΔΕΥΤΕΡΑ": 0, "ΤΡΙΤΗ": 1, "ΤΕΤΑΡΤΗ": 2, "ΠΕΜΠΤΗ": 3,
    "ΠΑΡΑΣΚΕΥΗ": 4, "ΣΑΒΒΑΤΟ": 5, "ΚΥΡΙΑΚΗ": 6,
}

_SEMESTER = re.compile(r"ΕΞΑΜΗΝ[ΟO]\s*(\d{1,2})")
_PERIOD = re.compile(r"ΕΞΕΤΑΣΤΙΚΗΣ\s+ΠΕΡΙΟΔΟΥ\s+([Α-ΩΪΫΆΈΉΊΌΎΏA-Z]+)\s*(\d{4})")
_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_TIME = re.compile(r"(\d{1,2})\s*[-–]\s*(\d{1,2})")

# A date cell that names an arrangement instead of a day.
_ARRANGED = ("ΣΥΝΕΝΝΟΗΣΗ", "ΣΥΜΦΩΝΑ ΜΕ ΤΟ ΠΡΟΓΡΑΜΜΑ")

# The ΜΑΘΗΜΑ cell of a continuation row: the exam is sat in two sittings and
# the cell explains where, rather than naming another course.
_PART_NOTE = re.compile(r"^(?:[ΑΒAB]['\u0384\u2019]?\s*ΜΕΡΟΣ|ΟΔΗΓΙΕΣ\s+ΣΤΟ)\b")

# Sanity band, read by ingestion.build_chunks. A period timetable that yields
# far fewer rows than this has not "found fewer exams" -- table detection has
# failed, and the right answer is to fall back rather than index a corpus that
# answers "πότε εξετάζεται X" with silence.
EXPECTED = {"exam": (20, 400)}


def _weekday(text: str) -> bool:
    return tables.looks_like_weekday(text, tuple(GREEK_DAYS))


# The columns this parser needs, and the ways the department has spelled them.
# ΗΜΕΡΝΙΑ is not a typo on our side: it is what the current PDFs print.
COLUMNS: tuple[Column, ...] = (
    Column("date", ("ΗΜΕΡΟΜΗΝΙΑ", "ΗΜΕΡΝΙΑ", "ΗΜΕΡ/ΝΙΑ", "ΗΜΕΡΟΜΗΝΙΑ ΕΞΕΤΑΣΗΣ",
                    "DATE"),
           detect=tables.looks_like_date),
    Column("day", ("ΗΜΕΡΑ", "DAY"), detect=_weekday),
    Column("time", ("ΩΡΑ", "ΩΡΕΣ", "ΩΡΑ ΕΞΕΤΑΣΗΣ", "TIME"),
           detect=tables.looks_like_time),
    Column("room", ("ΑΙΘΟΥΣΑ", "ΑΙΘΟΥΣΕΣ", "ΧΩΡΟΣ", "ROOM")),
    Column("course", ("ΜΑΘΗΜΑ", "ΜΑΘΗΜΑΤΑ", "ΤΙΤΛΟΣ ΜΑΘΗΜΑΤΟΣ", "COURSE"),
           required=True),
    Column("examiner", ("ΕΞΕΤΑΣΤΗΣ", "ΕΞΕΤΑΣΤΕΣ", "ΔΙΔΑΣΚΩΝ", "ΥΠΕΥΘΥΝΟΣ")),
    Column("course_code", ("ΚΩΔΙΚΟΣ", "ΚΩΔ", "CODE"),
           detect=tables.looks_like_code),
)

# Columns whose blank means "same as above". Both are merged cells in the PDF.
_INHERIT = ("date", "day", "time")


def parse(path: str) -> Iterator[Record]:
    # Path().name rather than split('/'): on Windows the separator is a
    # backslash, so splitting on '/' leaves the whole path in source_file and
    # every record claims to come from '..\storage\uploads\mona....pdf'.
    filename = Path(path).name
    doc = load(path)
    count = 0

    for record in _records(doc, filename):
        count += 1
        yield record

    low, high = EXPECTED["exam"]
    if not low <= count <= high:
        log.error("%s: %d exam records via %s, expected %d-%d — the layout may "
                  "have changed or table detection failed",
                  filename, count, doc.backend, low, high)


def _records(doc: Doc, filename: str) -> Iterator[Record]:
    header = _page_headers(doc)

    for table in doc.tables():
        page = table.page or 1
        semester, period = header.get(page, (None, ""))

        mapping = tables.find_mapping(table, COLUMNS)
        if mapping is None:
            continue
        if mapping.inferred:
            log.info("%s page %s: exam columns inferred from cell content",
                     filename, page)

        rows = tables.read_with(table, mapping, split_on=("time", "room"))
        rows = tables.fill_down(rows, _INHERIT, within=_same_date)

        state = _State()
        for row in rows:
            if not row.get("course"):
                continue
            # A row whose ΜΑΘΗΜΑ cell holds only the two-part notice belongs to
            # the exam above it, not to a course of its own. Left alone it
            # became a record titled "Α' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΚΥΠΕΣ) Β' ΜΕΡΟΣ
            # ΕΞΕΤΑΣΗΣ (ΑΦΕ) ΟΔΗΓΙΕΣ ΣΤΟ ECLASS", which the assistant then
            # reported as the last exam of the period.
            if state.last is not None and _is_part_note(row.get("course")):
                _attach_part(state.last, row)
                continue

            record = _build(row, semester, period, filename, page, state)
            if record is None:
                continue
            state.remember(record)
            yield record


class _State:
    """What a row inherits from the rows before it, inside one table."""

    def __init__(self) -> None:
        self.date: date | None = None
        self.day: str = ""
        self.time: str = ""
        self.last: Record | None = None

    def remember(self, record: Record) -> None:
        if record.metadata.get("date"):
            self.date = date.fromisoformat(record.metadata["date"])
            self.day = record.metadata.get("day", "") or self.day
        if record.metadata.get("time"):
            self.time = record.metadata["time"]
        self.last = record


def _same_date(previous, current) -> bool:
    """Inheritance stops at a date boundary.

    A time carried past a new date would give the first exam of a new day the
    previous day's hours -- confidently, and wrongly.
    """
    return not current.get("date") or current.get("date") == previous.get("date")


def _page_headers(doc: Doc) -> dict[int, tuple[int | None, str]]:
    """Semester and exam period per page.

    Read from the page's prose first and only then from its full text: a
    semester number inside a table cell is a course's semester, not the page's.
    """
    out: dict[int, tuple[int | None, str]] = {}
    prose: dict[int, list[str]] = {}
    for block in doc.blocks:
        if block.kind != "table" and block.text:
            prose.setdefault(block.page or 1, []).append(block.text)

    pages = sorted(set(prose) | {t.page or 1 for t in doc.tables()})
    for page in pages:
        text = "\n".join(prose.get(page, []))
        semester, period = _header_from(text)
        if semester is None or not period:
            full = doc.text(page=page)
            fallback_semester, fallback_period = _header_from(full)
            semester = semester if semester is not None else fallback_semester
            period = period or fallback_period
        out[page] = (semester, period)
    return out


def _header_from(text: str) -> tuple[int | None, str]:
    semester_match = _SEMESTER.search(text or "")
    period_match = _PERIOD.search(text or "")
    semester = int(semester_match.group(1)) if semester_match else None
    # .title() — the call, not the bound method. Without the parens the
    # f-string formats the method object's repr, which embeds id(), so every
    # record carried '<built-in method title of str object at 0x...>' and the
    # corpus text changed on every run.
    period = (f"{period_match.group(1).title()} {period_match.group(2)}"
              if period_match else "")
    return semester, period


def _is_part_note(course: str) -> bool:
    return bool(_PART_NOTE.match(norm_text(course)))


def _attach_part(record: Record, row) -> None:
    """Fold a second sitting into the exam it belongs to."""
    where = " ".join(x for x in (row.get("time"), row.get("room")) if x)
    detail = re.sub(r"\s+", " ", row.get("course")).strip()
    record.metadata["scheduling_note"] = " · ".join(
        x for x in (record.metadata.get("scheduling_note", ""),
                    f"{detail} {where}".strip()) if x
    )
    record.metadata["second_part_time"] = row.get("time")
    record.metadata["second_part_room"] = row.get("room")
    record.text = (record.text.rstrip() +
                   f" Η εξέταση γίνεται σε δύο μέρη: {detail} {where}."
                   .replace("  ", " "))


def _parse_date(raw: str) -> date | None:
    m = _DATE.search(raw or "")
    if not m:
        return None
    d, mo, y = (int(g) for g in m.groups())
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _build(row, semester: int | None, period: str, filename: str, page: int,
           state: _State) -> Record | None:
    course = re.sub(r"\s+", " ", row.get("course")).strip()
    if not course or norm_text(course) in ("ΜΑΘΗΜΑ",):
        return None

    raw_date = row.get("date")
    exam_date = _parse_date(raw_date)
    note = ""
    if exam_date is None:
        if any(tag in norm_text(raw_date) for tag in _ARRANGED):
            # "Σύμφωνα με το πρόγραμμα των Η/Υ" is one sentence written across
            # the merged ΗΜΕΡ/ΝΙΑ, ΗΜΕΡΑ, ΩΡΑ and ΑΙΘΟΥΣΑ cells. Read column by
            # column it stops at the date column's right edge and the remainder
            # lands in `day`, where it is discarded -- so the row came out as a
            # bare "Σύμφωνα με το πρόγραμμα" and the department that actually
            # sets the date was lost. That distinction is the whole answer to
            # "πού θα βρω την ημερομηνία εξέτασης".
            note = row.spanning_text("date", "day", "time", "room")
        else:
            exam_date = state.date

    # On a note row the ΗΜΕΡΑ / ΩΡΑ / ΑΙΘΟΥΣΑ columns hold the rest of the
    # sentence, not a weekday, a time or a room. Reading them as data produced
    # a "day" of "των" and a "room" of "Η/Υ".
    day = "" if note else (row.get("day") or
                           (state.day if exam_date == state.date else ""))
    if not day and exam_date and not note:
        for name, index in GREEK_DAYS.items():
            if index == exam_date.weekday():
                day = name
                break

    time_raw = "" if note else row.get("time")
    if not time_raw and not note and exam_date is not None and exam_date == state.date:
        time_raw = state.time
    tm = _TIME.search(time_raw)
    start_h, end_h = (int(tm.group(1)), int(tm.group(2))) if tm else (None, None)

    room = "" if note else row.get("room")
    examiners = [e.strip() for e in
                 re.split(r"[/,]| ΚΑΙ ", row.get("examiner")) if e.strip()]

    meta = {
        "kind": "exam",
        "semester": semester,
        "exam_period": period,
        "course": course,
        "course_norm": norm_text(course),
        "date": exam_date.isoformat() if exam_date else None,
        "day": day,
        "time": time_raw,
        "start_hour": start_h,
        "end_hour": end_h,
        "room": room,
        "examiners": examiners,
        "scheduling_note": note,
        "source_file": filename,
        "page": page,
    }
    # Only when the table actually has a code column; cross_link fills the rest
    # from the study guide.
    if row.get("course_code"):
        meta["course_code"] = row.get("course_code")

    when = (
        f"{day} {exam_date.strftime('%d/%m/%Y')}" if exam_date
        else (note or "χωρίς προγραμματισμένη ημερομηνία")
    )
    text = (
        f"Εξέταση μαθήματος: {course}. "
        f"Εξάμηνο: {semester}ο. Εξεταστική περίοδος: {period}. "
        f"Ημερομηνία: {when}. Ώρα: {time_raw or '—'}. "
        f"Αίθουσα: {room or '—'}. "
        f"Εξεταστής/ές: {', '.join(examiners) or '—'}."
    )

    key = f"{semester}-{meta['date'] or 'tba'}-{start_h or 0}-{slugify(course, 40)}"
    return Record(kind="exam", text=text, metadata=meta, source_file=filename,
                  page=page, natural_key=key)