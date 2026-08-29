"""
The weekly teaching timetable — "ΠΡΟΓΡΑΜΜΑ ΧΕΙΜΕΡΙΝΟΥ/ΕΑΡΙΝΟΥ ΕΞΑΜΗΝΟΥ".

One page per semester, and for the 7th, 8th and 9th one page per specialisation.
Each page is a grid: an hour column down the left, weekdays across the top, and
a cell holding the course, whoever teaches it and the room.

Emits one `timetable_slot` record per filled cell. A slot, not a course, is the
unit: "πότε έχω Ηλεκτρικά Κυκλώματα" and "τι έχω Δευτέρα στις 11" are both
answered by filtering slots, and a course that meets four times a week is four
rows rather than one row with a list nothing can filter on.

Two things learned from the exam parser apply here:

* Days come from the HEADER ROW, never from position. The spring 4th-semester
  page has no Τρίτη column at all, so a fixed Δευτέρα..Παρασκευή mapping would
  silently shift every lecture on that page one day earlier.
* A cell is read by column band, so a value that pdfplumber clips into a narrow
  cell is still collected.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pdfplumber

from doc_parsing.models import Record
from funcs.rag.normalize import norm_text, slugify

log = logging.getLogger(__name__)

# Sanity band. Below the floor something has stopped matching; above the ceiling
# the grid is being read as noise.
EXPECTED_COURSES = (20, 400)

EXPECTED = {"timetable_course": EXPECTED_COURSES}

# Folded form -> the label to store. norm_text strips accents, so capitalising
# its output gives "Τριτη"; the stored value has to be the real word or every
# comparison against a user's "Τρίτη" fails.
DAY_ORDER = ("Δευτέρα", "Τρίτη", "Τετάρτη", "Πέμπτη", "Παρασκευή")

DAYS = {
    "ΔΕΥΤΕΡΑ": "Δευτέρα",
    "ΤΡΙΤΗ": "Τρίτη",
    "ΤΕΤΑΡΤΗ": "Τετάρτη",
    "ΠΕΜΠΤΗ": "Πέμπτη",
    "ΠΑΡΑΣΚΕΥΗ": "Παρασκευή",
}

_HOUR = re.compile(r"^\s*(\d{1,2})\s*[-–—]\s*(\d{1,2})\s*$")
# `ΕΞΑΜΗΝ\s*Ο`, not `ΕΞΑΜΗΝΟ`: one spring page extracts as "ΕΞΑΜΗΝ Ο 8ο"
# with a space inside the word, and that page lost its semester entirely --
# 37 slots filed under no semester at all.
_SEMESTER = re.compile(r"ΕΞΑΜΗΝ\s*Ο\s*(\d{1,2})", re.IGNORECASE)
_YEAR = re.compile(r"(\d{4})\s*[-–—]\s*(\d{4})")
_TRACK_LINE = re.compile(r"ΚΑΤΕΥΘΥΝΣ(?:Η|ΕΙΣ)\s*:?\s*(.+)")

# The room is written in brackets at the end of the teacher line: "ΚΟΥΝΑΒΗΣ (ΒΑ)".
_ROOM = re.compile(r"\(([^)]{1,40})\)\s*$")

# ΚΥΠΕΣ is written WITHOUT brackets -- "ΔΙΑΔΙΚΑΣΤΙΚΟΣ ΠΡΟΓΡΑΜΜΑΤΙΣΜΟΣ Ε" on one
# line and "ΚΥΠΕΣ II" on the next -- so _ROOM never saw it and the name ended up
# in the course title ("ΤΕΧΝΙΚΟ ΣΧΕΔΙΟ ΚΥΠΕΣ Ι,II") or as a teacher called
# "ΚΥΠΕΣ II". Thirteen spring records were affected and none of them recorded a
# room at all.
#
# The suffix is a hall number in Latin or Greek numerals, optionally a list:
# "ΚΥΠΕΣ", "ΚΥΠΕΣ II", "ΚΥΠΕΣ ΙΙI", "ΚΥΠΕΣ Ι,II".
_KYPES = re.compile(r"\bΚΥΠΕΣ\b(?:\s*[ΙΙIVX]+(?:\s*,\s*[ΙΙIVX]+)*)?", re.IGNORECASE)
# A trailing marker on the course line: Φ = φροντιστήριο, Ε = εργαστήριο.
# A standalone Φ or Ε anywhere in the cell, not only at the end. It is often on
# the COURSE line -- "ΓΡΑΜΜΙΚΗ ΑΛΓΕΒΡΑ Φ" followed by the teacher line -- so
# anchoring to the end of the cell found 4 tutorials in a document that has
# dozens. Latin E included: the source mixes it with Greek Ε.
_SESSION = re.compile(r"(?:^|\s)([ΦΕE])(?=\s|$)")
# A line that is only surnames joined by slashes. Deliberately excludes any
# line with an internal space, because that is how a course title looks.
_NAME_LINE = re.compile(
    r"^[Α-ΩΆΈΉΊΌΎΏ][Α-ΩΆΈΉΊΌΎΏα-ωά-ώ.]*"
    r"(?:\s*/\s*[Α-ΩΆΈΉΊΌΎΏ][Α-ΩΆΈΉΊΌΎΏα-ωά-ώ.]*)*\s*/?$"
)
_GROUP = re.compile(r"ΟΜΑΔ[ΑΕΣ]?\s*\.?\s*([Α-Ω0-9]{1,2}(?:\s*/\s*[Α-Ω0-9]{1,2})?)")

SESSION_LABELS = {"Θ": "Θεωρία", "Φ": "Φροντιστήριο", "Ε": "Εργαστήριο"}


def _period(text: str) -> str:
    folded = norm_text(text)
    if "ΕΑΡΙΝΟΥ" in folded:
        return "εαρινό"
    if "ΧΕΙΜΕΡΙΝΟΥ" in folded:
        return "χειμερινό"
    return ""


def _page_context(text: str) -> dict:
    """Semester, specialisation, period and academic year, from the page head."""
    out: dict[str, str] = {"period": _period(text)}

    m = _SEMESTER.search(text)
    if m:
        out["semester"] = m.group(1)

    m = _YEAR.search(text)
    if m:
        out["academic_year"] = f"{m.group(1)}-{m.group(2)}"

    # The track line can name two specialisations sharing a timetable
    # ("ΚΑΤΕΥΘΥΝΣΗ ΕΠΙΚΟΙΝΩΝΙΕΣ – ΚΑΤΕΥΘΥΝΣΗ ΤΕΧΝΟΛΟΓΙΑ ΤΗΣ ΠΛΗΡΟΦΟΡΙΑΣ").
    # Kept whole: splitting it would claim each course belongs to one of them,
    # which the page does not say.
    for line in text.split("\n"):
        m = _TRACK_LINE.search(line)
        if m:
            track = re.sub(r"\s+", " ", m.group(1)).strip(" -–—,")
            if track:
                out["track"] = track
            break
    return out


def _split_sessions(lines: list[str]) -> list[list[str]]:
    """
    One cell can hold two different sessions.

    Πέμπτη 15-16 of the first semester carries both ΑΓΓΛΙΚΑ and an ΕΙΣΑΓΩΓΗ ΣΤΟΥΣ
    ΥΠΟΛΟΓΙΣΤΕΣ lab; read as one entry the course came out as
    "ΑΓΓΛΙΚΑ ΤΟΓΙΑ (ΗΛ5) EΙΣAΓΩΓΗ ΣΤΟΥΣ ΥΠΟΛΟΓΙΣΤΕΣ" -- a course nobody teaches.

    Each session ends with its own room in brackets, so a line carrying a room
    closes the group. A cell with one room, which is nearly all of them, comes
    back unchanged.
    """
    groups: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        current.append(line)
        if _ROOM.search(line):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups or [lines]


def _parse_cell(raw: str) -> dict | None:
    """
    Split a timetable cell into course, teachers, room and session type.

    The shape is consistent but loose:

        ΣΥΓΧΡΟΝΗ ΦΥΣΙΚΗ
        ΚΟΥΝΑΒΗΣ (ΒΑ)

        ΛΟΓΙΣΜΟΣ ΣΥΝΑΡΤΗΣΕΩΝ ΜΙΑΣ
        ΜΕΤΑΒΛΗΤΗΣ
        ΟΜΑΔΑ Β ΤΣΙΓΓΕΛΗΣ (ΗΛ5) Φ

    The teacher line is identified as the one carrying the room in brackets, or
    failing that the last line. Everything above it is the course title, which
    wraps freely.
    """
    lines = raw if isinstance(raw, list) else [
        re.sub(r"\s+", " ", ln).strip()
        for ln in (raw or "").split("\n") if ln.strip()
    ]
    if not lines:
        return None

    joined = " ".join(lines)
    session = "Θ"
    m = _SESSION.search(joined)
    if m:
        session = "Ε" if m.group(1) in "ΕE" else "Φ"

    group = ""
    m = _GROUP.search(joined)
    if m:
        group = m.group(1).replace(" ", "")

    # The room can sit on EITHER line -- "ΚΟΥΝΑΒΗΣ (ΒΑ)" puts it with the
    # teacher, "ΓΡΑΜΜΙΚΗ ΑΛΓΕΒΡΑ (ΒΑ) / ΔΑΣΚΑΛΑΚΗ" puts it with the course. So
    # the room is searched for across all lines, and the teacher line is simply
    # the LAST one. Keying the teacher line off the room instead read
    # "ΓΡΑΜΜΙΚΗ ΑΛΓΕΒΡΑ" as the name of the person teaching it.
    room = ""
    for line in reversed(lines):
        m = _ROOM.search(line)
        if m:
            room = m.group(1).strip()
            break
    if not room:
        m = _KYPES.search(joined)
        if m:
            room = re.sub(r"\s+", " ", m.group(0)).strip()

    # A single-line cell is a course with no named teacher, not a teacher with
    # no course.
    teacher_index = len(lines) - 1 if len(lines) > 1 else -1

    # The teacher block itself can wrap. "ΨΗΦΙΑΚΗ ΛΟΓΙΚΗ / ΑΝΤΩΝΑΚΟΠΟΥΛΟΣ/ /
    # ΦΑΚΩΤΑΚΗΣ (ΒΑ)" is three lines, and taking only the last one left
    # "ΑΝΤΩΝΑΚΟΠΟΥΛΟΣ" glued to the course title -- which split one course into
    # two records with different names, so neither had its full timetable.
    #
    # The room is sometimes alone on the last line -- "ΗΛΕΚΤΡΟΑΚΟΥΣΤΙΚΗ /
    # ΜΟΥΡΤΖΟΠΟΥΛΟΣ/ΧΑΤΖΗΑΝΤΩΝΙΟΥ / (Αίθουσα Η/Υ-Τ&ΤΠ)". Then the last line
    # holds no name at all and the teachers are the line above it.
    if (teacher_index > 1
            and not _ROOM.sub("", lines[teacher_index]).strip(" -–—/,")):
        teacher_index -= 1

    # Then walk back over any further name lines. Two things mark one: it ends
    # unfinished ("ΑΝΤΩΝΑΚΟΠΟΥΛΟΣ/"), or it is nothing but capitalised surnames
    # joined by slashes ("ΔΕΛΗΓΙΑΝΝΗ/ΣΑΚΕΛΛΑΡΙΟΣ"). A course title has spaces
    # between ordinary words, so it does not match -- which is what stops the
    # walk. Guarded by `> 1` so a one-word title is never consumed as a name.
    while teacher_index > 1 and (
            lines[teacher_index - 1].rstrip().endswith(("/", ","))
            or _NAME_LINE.match(lines[teacher_index - 1])):
        teacher_index -= 1

    title_lines = lines[:teacher_index] if teacher_index > 0 else lines
    course = " ".join(title_lines)
    teacher_raw = " ".join(lines[teacher_index:]) if teacher_index >= 0 else ""

    # Strip the room, the group marker and the trailing session letter off the
    # teacher line; what remains is the names.
    teacher_raw = _ROOM.sub("", teacher_raw)
    teacher_raw = _GROUP.sub("", teacher_raw)
    teacher_raw = _KYPES.sub("", teacher_raw)
    teacher_raw = _SESSION.sub("", teacher_raw).strip(" -–—/,")
    teachers = [t.strip() for t in re.split(r"[/,]", teacher_raw) if t.strip()]

    # A cell whose only content was a group or session marker is not a lecture.
    course = _ROOM.sub("", course)
    course = _KYPES.sub("", course)
    course = _GROUP.sub("", course)
    course = _SESSION.sub("", course).strip(" -–—/,")

    # ΚΥΠΕΣ is the computer centre: anything held there is a lab, whether or not
    # the cell carries the Ε marker. The department writes the room and omits
    # the marker often enough that trusting the marker alone mislabelled these
    # as lectures.
    if room and "ΚΥΠΕΣ" in norm_text(room):
        session = "Ε"
    if not course:
        return None

    return {"course": course, "teachers": teachers, "room": room,
            "session": session, "group": group}


def _day_columns(header: list) -> dict[int, str]:
    """Column index -> weekday, read from the header row."""
    out: dict[int, str] = {}
    for index, cell in enumerate(header):
        folded = norm_text(cell or "")
        for folded_day, label in DAYS.items():
            if folded_day in folded:
                out[index] = label
                break
    return out


# A course meets several times a week, and the natural question is "πότε έχω
# X", not "what is in the Monday 11am cell". So the slots are collected and one
# record is emitted per course, listing every meeting.
#
# The cost of grouping is that "τι έχω Δευτέρα στις 11" no longer maps to a
# single record, so `days`, `times` and `session_types` are kept as joined
# strings and matched by containment -- the same treatment `examiners` gets in
# the exam parser, and for the same reason.
GroupKey = tuple[str, str, str, str]   # period, semester, track, course


def _order(slot: dict) -> tuple:
    """Monday first, then by hour. Sorting by string would put 10-11 before 9-10."""
    try:
        index = DAY_ORDER.index(slot["day"])
    except ValueError:
        index = len(DAY_ORDER)
    return (index, slot["start"])


def _merge_consecutive(slots: list[dict]) -> list[dict]:
    """
    Collapse 9-10 + 10-11 + 11-12 on the same day into one 9-12 block.

    The grid stores one row per hour, so a three-hour lecture appears three
    times. Listing it that way reads as three separate lectures; the department
    thinks of it as one.
    """
    merged: list[dict] = []
    for slot in sorted(slots, key=_order):
        last = merged[-1] if merged else None
        if (last
                and last["day"] == slot["day"]
                and last["room"] == slot["room"]
                and last["session"] == slot["session"]
                and last["group"] == slot["group"]
                and last["end"] == slot["start"]):
            last["end"] = slot["end"]
            continue
        merged.append(dict(slot))
    return merged


def _course_record(key: GroupKey, slots: list[dict], filename: str,
                   pageno: int, academic_year: str) -> Record:
    period, semester, track, course = key
    meetings = _merge_consecutive(slots)

    # Union across meetings, order preserved, duplicates dropped.
    def unique(values):
        seen, out = set(), []
        for v in values:
            if v and v not in seen:
                seen.add(v)
                out.append(v)
        return out

    teachers = unique(t for s in slots for t in s["teachers"])
    rooms = unique(s["room"] for s in meetings)
    days = unique(s["day"] for s in meetings)
    kinds = unique(SESSION_LABELS.get(s["session"], "Θεωρία") for s in meetings)
    groups = unique(s["group"] for s in meetings)

    period_of = {"χειμερινό": "χειμερινού", "εαρινό": "εαρινού"}.get(period, period)

    lines = []
    for s in meetings:
        label = SESSION_LABELS.get(s["session"], "Θεωρία")
        where = f", {s['room']}" if s["room"] else ""
        group = f", Ομάδα {s['group']}" if s["group"] else ""
        lines.append(f"- {s['day']} {s['start']}-{s['end']} ({label}{where}{group})")

    text = (
        f"Ωρολόγιο πρόγραμμα {period_of} εξαμήνου {academic_year}: το μάθημα "
        f"«{course}»"
        + (f" του {semester}ου εξαμήνου" if semester else "")
        + (f" ({track})" if track else "")
        + " διδάσκεται:\n" + "\n".join(lines)
    )
    if teachers:
        text += "\nΔιδάσκοντες: " + ", ".join(teachers) + "."
    text += f"\nΣυνολικά {len(meetings)} " + ("συνάντηση" if len(meetings) == 1
                                              else "συναντήσεις") + " την εβδομάδα."

    return Record(
        kind="timetable_course",
        text=text,
        metadata={
            "kind": "timetable_course",
            "course": course,
            "semester": semester,
            "track": track,
            "period": period,
            "academic_year": academic_year,
            "teachers": teachers,
            # Joined rather than nested: chunk metadata is flattened before
            # indexing, and these are what "τι έχω Δευτέρα" filters on.
            "days": ", ".join(days),
            "times": ", ".join(f"{s['day']} {s['start']}-{s['end']}" for s in meetings),
            "rooms": ", ".join(rooms),
            "session_type": ", ".join(kinds),
            "group": ", ".join(groups),
            "n_sessions": len(meetings),
            "source_file": filename,
            "page": pageno,
        },
        source_file=filename,
        page=pageno,
        natural_key=slugify(f"{period}-{semester}-{track}-{course}", 90),
    )


def parse(path: str | Path):
    filename = Path(path).name
    grouped: dict[GroupKey, list[dict]] = {}
    where: dict[GroupKey, tuple[int, str]] = {}
    slot_count = 0

    with pdfplumber.open(str(path)) as pdf:
        for pageno, page in enumerate(pdf.pages, start=1):
            context = _page_context(page.extract_text() or "")

            for table in page.find_tables():
                rows = table.extract()
                if not rows:
                    continue
                columns = _day_columns(rows[0])
                if not columns:
                    # Not a timetable grid: a legend or a signature block.
                    continue

                for row in rows[1:]:
                    if not row:
                        continue
                    m = _HOUR.match(str(row[0] or ""))
                    if not m:
                        continue
                    start, end = int(m.group(1)), int(m.group(2))

                    for index, day in columns.items():
                        if index >= len(row):
                            continue
                        raw_lines = [re.sub(r"\s+", " ", ln).strip()
                                     for ln in str(row[index] or "").split("\n")
                                     if ln.strip()]
                        for group_lines in _split_sessions(raw_lines):
                            cell = _parse_cell(group_lines)
                            if cell is None:
                                continue
                            slot_count += 1
                            key = (context.get("period", ""),
                                   context.get("semester", ""),
                                   context.get("track", ""),
                                   cell["course"])
                            grouped.setdefault(key, []).append(
                                {**cell, "day": day, "start": start, "end": end}
                            )
                            where.setdefault(
                                key, (pageno, context.get("academic_year", ""))
                            )

    for key, slots in grouped.items():
        pageno, year = where[key]
        yield _course_record(key, slots, filename, pageno, year)

    low, high = EXPECTED_COURSES
    if not low <= len(grouped) <= high:
        log.warning("%s: %d timetable courses from %d slots, outside the "
                    "expected %d-%d. Check the grid detection.",
                    filename, len(grouped), slot_count, low, high)
    else:
        log.info("%s: %d timetable courses from %d slots",
                 filename, len(grouped), slot_count)