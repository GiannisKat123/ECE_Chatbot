"""
Exam schedules: `jan2026_v3.pdf`, `monasept2026_v1__1_.pdf`,
`zigasept2026_v1__1_.pdf`, and whatever they are called next term.

ONE RECORD PER EXAM, NEVER SPLIT
--------------------------------
Each row is a complete answer to "πότε εξετάζεται X" -- date, weekday, hour,
room, course, examiner. Splitting one produces two fragments that each answer
nothing, which is why `exam` belongs in `settings.atomic_kinds`.

WHAT THIS DOCUMENT DOES THAT NAIVE PARSING GETS WRONG
-----------------------------------------------------
* The header alternates between ΗΜΕΡΟΜΗΝΙΑ (January) and ΗΜΕΡ/ΝΙΑ
  (September) across editions of the same document. Resolved by role, so both
  work and neither is hard-coded.

* A date cell is merged across several exams. `grids.forward_fill` carries it
  down, over the date and weekday columns only -- named by role, not index.

* Several exams share one grid row as stacked sub-rows. The 7th-semester
  September table does this on nearly every date. `grids.split_stacked`
  expands them; without it, 28/8 reads as one exam in two rooms at two times.

* Some rows have no date at all: "Σε συνεννόηση με τον καθηγητή",
  "Σύμφωνα με το πρόγραμμα των Η/Υ". These are real, answerable records --
  the answer is "arrange it with the lecturer" -- so they are kept with
  `date` empty and the phrase preserved in `scheduling_note`. Dropping them
  would make the assistant say no exam exists.

* The banner above each table names the semester, and only the banner does.
  `table_fields.canonical_fields` is given the banner rows as `captions` for
  exactly this reason.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, line_repair, loader
from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "exam_schedule"

# Health band, read by `funcs.ingestion._health`.
#
# The three schedules in the corpus produce 47 (January), 41 (mona September)
# and 45 (ziga September) exam records. The band is wide enough for a term
# with more electives and narrow enough that the collapse this exists to catch
# -- a re-laid-out table yielding three rows instead of forty -- trips it.
EXPECTED = {"exam": (20, 400)}

# Rows whose date cell is a sentence rather than a date. Kept as records.
_NOTE_WORDS = ("ΣΥΝΕΝΝΟΗΣΗ", "ΣΥΜΦΩΝΑ ΜΕ ΤΟ ΠΡΟΓΡΑΜΜΑ", "ΠΡΟΓΡΑΜΜΑ ΤΩΝ")

# One exam sat in two sittings, and the course column names the sittings
# rather than repeating the course.
#
#     23/9 | ΤΕΤΑΡΤΗ | 9-12  | ΚΥΠΕΣ  | ΑΝΑΛΥΣΗ ΔΙΚΤΥΩΝ ΙΣΧΥΟΣ    | ΒΟΒΟΣ
#                      12-15   Α.Φ.Ε.   Α' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΚΥΠΕΣ)
#                                       Β' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΑΦΕ)
#                                       ΟΔΗΓΙΕΣ ΣΤΟ ECLASS
#
# The split into two sittings is right -- they are at different times in
# different rooms and a student needs both. What is wrong is the second
# record's TITLE, which came out as "Α' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΚΥΠΕΣ) Β' ΜΕΡΟΣ
# ΕΞΕΤΑΣΗΣ (ΑΦΕ) ΟΔΗΓΙΕΣ ΣΤΟ ECLASS": a course that does not exist, which no
# question can retrieve and which a reader cannot connect to the exam it
# belongs to.
#
# So these phrases are lifted out of the title into `exam_part`, and a
# sub-row left with no title inherits the one above it.
_PART_RE = re.compile(
    r"[ΑΒΓΔΕ]['\u0384\u2019\u02bc]?\s*ΜΕΡΟΣ[^Α-Ω]*(?:ΕΞΕΤΑΣ\w*)?\s*(?:\([^)]*\))?",
    re.IGNORECASE,
)
_INSTRUCTION_RE = re.compile(r"ΟΔΗΓΙΕΣ[^.]*", re.IGNORECASE)


def _split_part(course: str) -> tuple[str, list[str], list[str]]:
    """
    Separate a course title from the sitting labels printed with it.

    Returns (title, sitting labels in printed order, other notes). An empty
    title means the cell held nothing but labels, and the caller inherits the
    title from the sub-row above.

    The labels come back as a LIST rather than one joined string. They are
    printed in the same order as the sittings, so the caller can hand the
    first to the first sub-row and the second to the second -- which is what
    the document means, and what one joined string cannot express.
    """
    if not course:
        return "", [], []
    folded = grids.strip_accents(course).upper()
    if "ΜΕΡΟΣ" not in folded and "ΟΔΗΓΙΕΣ" not in folded:
        return course, [], []

    parts: list[str] = []
    notes: list[str] = []

    def take_part(match):
        """Regex callback: collect a matched part label and remove it from the text."""
        text = match.group(0).strip(" -\u2013,")
        if text:
            parts.append(text)
        return " "

    def take_note(match):
        """Regex callback: collect a matched note and remove it from the text."""
        text = match.group(0).strip(" -\u2013,")
        if text:
            notes.append(text)
        return " "

    stripped = _PART_RE.sub(take_part, course)
    stripped = _INSTRUCTION_RE.sub(take_note, stripped)
    return grids.flatten(stripped), parts, notes


def score(probe) -> float:
    """See registry.py for what a scorer may look at and why."""
    if probe.document is None:
        return 0.0

    value = 0.0

    # The masthead. Strongest single signal, and the one most likely to be
    # rewritten, so it is worth less than half the total on its own.
    if probe.has_any("ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΕΩΝ", "ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΤΙΚΗΣ",
                     "ΕΞΕΤΑΣΤΙΚΗΣ ΠΕΡΙΟΔΟΥ"):
        value += 0.4

    # The shape. A table carrying date + course + examiner columns is an exam
    # schedule regardless of what the page is titled.
    with_roles = probe.tables_with_roles("date", "course", "examiners")
    if with_roles:
        value += 0.45
    elif probe.tables_with_roles("date", "course"):
        value += 0.25

    # Distinguishes it from the weekly timetable, whose tables also carry
    # course cells but whose columns are weekday NAMES rather than a weekday
    # column, and which never has an examiner column.
    if probe.tables_with_roles("room") and with_roles:
        value += 0.1

    # A weekly timetable that happens to mention exams must not win here.
    if probe.has_any("ΩΡΟΛΟΓΙΟ ΠΡΟΓΡΑΜΜΑ", "ΠΡΟΓΡΑΜΜΑ ΧΕΙΜΕΡΙΝΟΥ ΕΞΑΜΗΝΟΥ",
                     "ΠΡΟΓΡΑΜΜΑ ΕΑΡΙΝΟΥ ΕΞΑΜΗΝΟΥ"):
        value -= 0.35

    return value


def _note_in_row(raw, roles: dict[str, int]) -> str | None:
    """The scheduling note in any column before the course, or None."""
    limit = roles.get("course", len(raw))
    for cell in raw[:limit]:
        note = _note_in(cell)
        if note:
            return note
    return None


def _note_in(value: str) -> str | None:
    """The value if it contains a note word (e.g. a remark), else None."""
    folded = grids.strip_accents(value).upper()
    return value if any(w in folded for w in _NOTE_WORDS) else None


def parse(path: str | Path) -> Iterator[Record]:
    """
    Parse an exam-schedule PDF into one 'exam' Record per sitting (course, date, time, room, period).
    """
    from funcs import table_fields

    path = Path(path)
    document = loader.load(path)
    seen = 0
    above = grids.captions_for_tables(document)
    # The title of the previous sub-row, for a sitting that names no course.
    previous_course = ""

    for table in getattr(document, "tables", []) or []:
        rows = grids.table_grid(table)
        if not rows:
            continue

        header_index = grids.header_row(rows)
        if header_index is None:
            continue

        roles = grids.role_columns(rows[header_index])
        if "course" not in roles:
            # Not an exam table. The mastheads on these PDFs are themselves
            # laid out as tables and would otherwise produce junk records.
            continue

        # Banner rows inside the table first, then the lines printed above
        # it. Order matters: canonical_fields takes the FIRST caption that
        # yields a semester, and a table that states its own semester must
        # win over the page heading.
        captions = (grids.captions_above(rows, header_index)
                    + above.get(getattr(table, "self_ref", None), []))
        page = grids.table_page(table)
        lookup = line_repair.lookup_for(path, page)

        # Which printed columns already have a canonical home. Anything NOT in
        # here is a column this package has no role for and gets appended to
        # the record text verbatim; anything in here must not be, or every
        # record repeats its own date and examiner as unlabelled trailing
        # text. The old test compared VALUES, and "3/9/2026" does not equal
        # the canonical "2026-09-03", so every dated row echoed itself.
        header_names = [grids.flatten(c) for c in rows[header_index]]
        consumed = {header_names[i] for i in roles.values()
                    if i < len(header_names) and header_names[i]}

        # Merge-repair only the columns that are actually merged in the
        # original. Forward-filling the course column would copy a title onto
        # the next exam.
        mergeable = [roles[r] for r in ("date", "weekday") if r in roles]
        body = grids.forward_fill(rows, mergeable, stop=_note_in)

        # Sub-rows are collected per source grid row, so the sitting labels
        # printed once in a shared cell can be distributed across the sittings
        # they name. See _flush_group.
        pending: list[dict] = []
        current_group = None

        for fields, raw, group in grids.rows_as_dicts(body, header_index, lookup):
            if group != current_group:
                for record in _flush_group(pending):
                    yield record
                    seen += 1
                pending = []
                current_group = group

            canonical = table_fields.canonical_fields(fields, captions=captions)

            # What the document actually PRINTED in each roled column, before
            # parsing. Needed because a cell that does not parse into a date,
            # a time or a room still says something a student needs to read --
            # "Σύμφωνα με το πρόγραμμα των Η/Υ" is the answer to "πότε and πού
            # εξετάζεται", not a missing value.
            printed = {role: grids.flatten(raw[i])
                       for role, i in roles.items() if i < len(raw)}

            course = canonical.get("course") or ""
            course, parts, notes = _split_part(course)
            if not course.strip():
                if not previous_course:
                    continue
                course = previous_course
            else:
                previous_course = course
            canonical["course"] = course

            metadata: dict = dict(fields)          # printed headers, as printed
            metadata.update(canonical)             # stable keys alongside

            # metadata_schema's canonical vocabulary. `date` is what
            # DateAwarePostProcessor and structured.extremes sort on, and it
            # has to be the ISO form or neither works.
            metadata["kind"] = "exam"
            metadata["date"] = canonical.get("date_iso", "")
            metadata["time"] = canonical.get("time_start", "")
            metadata["room"] = canonical.get("room", "")
            metadata["examiners"] = canonical.get("examiners", "")
            metadata["course_title"] = course
            metadata["course"] = course
            metadata["identifiers"] = table_fields.row_identifiers(canonical)

            # A row whose date column holds a sentence rather than a date.
            #
            # Read from the RAW row, not from `fields`: `fields` omits empty
            # cells, so its key order does not line up with column indices.
            # Scanned across every column BEFORE the course, because the note
            # is printed in a cell merged across date, day, time and room and
            # docling may attribute it to any of them.
            note = _note_in_row(raw, roles)
            if note:
                # The note is not a date, a time or a room, and must not be
                # indexed as one. It must also not inherit the values
                # forward_fill carried down from the row above: without this,
                # "Σύμφωνα με το πρόγραμμα των Η/Υ" came out as an exam on
                # Πέμπτη, a weekday belonging to a different exam entirely.
                for key in ("date_iso", "date_md", "weekday",
                            "time_start", "time_end", "room"):
                    canonical[key] = ""
                metadata["date"] = ""
                metadata["time"] = ""
                metadata["room"] = ""
                metadata["weekday"] = ""
                metadata["scheduling_note"] = note

                # Drop the copies stored under the printed headers, so the
                # note cannot reach a `where` filter as a room.
                for key, value in list(metadata.items()):
                    if isinstance(value, str) and _note_in(value) and key != "scheduling_note":
                        metadata.pop(key, None)

                # The note IS the answer to "πότε και πού", so it belongs in
                # the text even though no field can hold it.
                printed = {"date": note, "time": printed.get("time", ""),
                           "room": printed.get("room", "") or note}

            for caption in captions:
                period = _exam_period(caption)
                if period:
                    metadata.setdefault("exam_period", period)

            pending.append({
                "canonical": canonical, "fields": fields, "captions": captions,
                "consumed": consumed, "printed": printed, "metadata": metadata,
                "page": page, "parts": parts, "notes": notes,
            })

        for record in _flush_group(pending):
            yield record
            seen += 1

    log.info("%s: %d exam record(s)", path.name, seen)


def _flush_group(pending: list[dict]):
    """
    Turn one grid row's sub-rows into records, distributing sitting labels.

    A course examined in two sittings prints the labels once, stacked in the
    course cell:

        9-12  | ΚΥΠΕΣ  | ΑΝΑΛΥΣΗ ΔΙΚΤΥΩΝ ΙΣΧΥΟΣ
        12-15 | Α.Φ.Ε. | Α' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΚΥΠΕΣ)
                         Β' ΜΕΡΟΣ ΕΞΕΤΑΣΗΣ (ΑΦΕ)

    Which line belongs to which sitting is not recoverable from the geometry
    -- all three labels sit inside the second sub-row's band -- but it IS
    recoverable from the ORDER. The labels are printed in sitting order, so
    when a row yields exactly as many labels as sittings, the nth label
    describes the nth sitting.

    Attaching all of them to one record, as this did before, tells a student
    reading the 12-15 sitting that it is both the ΚΥΠΕΣ part and the Α.Φ.Ε.
    part, and tells the 9-12 sitting nothing at all.

    When the counts do not line up the labels are left where they were found,
    because a guessed distribution is worse than an untidy one.
    """
    if not pending:
        return

    labels = [label for entry in pending for label in entry["parts"]]
    if labels and len(labels) == len(pending):
        for entry, label in zip(pending, labels):
            entry["parts"] = [label]

    # Instructions ("ΟΔΗΓΙΕΣ ΣΤΟ ECLASS") apply to the whole exam, not to one
    # sitting, so every record carries them.
    shared = [note for entry in pending for note in entry["notes"]]

    for entry in pending:
        part = " ".join(entry["parts"])
        if part:
            entry["metadata"]["exam_part"] = part
        if shared:
            entry["metadata"]["exam_note"] = " ".join(dict.fromkeys(shared))

        yield Record(
            kind="exam",
            text=_render(entry["canonical"], entry["fields"], entry["captions"],
                         entry["consumed"], entry["printed"], part,
                         " ".join(dict.fromkeys(shared))),
            metadata=entry["metadata"],
            page=entry["page"],
        )


def _exam_period(caption: str) -> str | None:
    """Exam period named in a table caption, e.g. 'Ιουνιου 2025', or None."""
    folded = grids.strip_accents(caption).upper()
    for month in ("ΙΑΝΟΥΑΡΙΟΥ", "ΦΕΒΡΟΥΑΡΙΟΥ", "ΙΟΥΝΙΟΥ", "ΣΕΠΤΕΜΒΡΙΟΥ"):
        if month in folded:
            year = re.search(r"\b(20\d{2})\b", folded)
            return f"{month.title()} {year.group(1)}" if year else month.title()
    return None


def _render(canonical: dict, fields: dict, captions: list[str],
            consumed: set[str] | None = None,
            printed: dict[str, str] | None = None,
            part: str = "", note: str = "") -> str:
    """
    The sentence a student would read.

    Prose rather than a pipe-separated row: this text is what the embedding
    sees, and "ΨΗΦΙΑΚΗ ΕΠΕΞΕΡΓΑΣΙΑ ΣΗΜΑΤΩΝ | 19.01.2026 | 15-18 | ΗΛ5" embeds
    as a list of tokens, while a sentence embeds near the question that asks
    for it. The metadata block that `indexing._context_meta` prints above the
    passage carries the same values in labelled form for the model to quote.
    """
    course = canonical.get("course", "")
    bits = [f"Εξέταση: {course}."]
    if part:
        bits.append(f"Μέρος εξέτασης: {part}.")
    if note:
        bits.append(f"{note}.")

    when = []
    if canonical.get("weekday"):
        when.append(canonical["weekday"].title())
    if canonical.get("date_iso"):
        iso = canonical["date_iso"]
        when.append(f"{iso[8:10]}/{iso[5:7]}/{iso[0:4]}")
    elif canonical.get("date_md"):
        month_day = canonical["date_md"]
        when.append(f"{month_day[3:5]}/{month_day[0:2]}")
    if canonical.get("time_start"):
        when.append(f"{canonical['time_start']}-{canonical.get('time_end', '')}".rstrip("-"))
    printed = printed or {}

    if when:
        bits.append("Ημερομηνία και ώρα: " + ", ".join(when) + ".")
    else:
        # Nothing parsed, but the column was not empty. Print it verbatim
        # rather than leaving the record silent about when the exam is: the
        # metadata stays blank so no filter can match a sentence, and the
        # reader still gets the instruction the department published.
        raw_when = " ".join(
            v for v in (printed.get("date"), printed.get("time")) if v
        )
        if raw_when:
            bits.append(f"Ημερομηνία και ώρα: {raw_when}.")

    if canonical.get("room"):
        bits.append(f"Αίθουσα: {canonical['room']}.")
    elif printed.get("room"):
        bits.append(f"Αίθουσα: {printed['room']}.")
    if canonical.get("examiners"):
        bits.append("Εξεταστής: " + ", ".join(canonical["examiners"]) + ".")
    if canonical.get("semester"):
        bits.append(f"Εξάμηνο: {canonical['semester']}ο.")
    for caption in captions:
        if grids.strip_accents(caption).upper().startswith("ΠΡΟΓΡΑΜΜΑ"):
            bits.append(caption + ".")
            break

    # Anything the table printed that has no role -- a new column next term --
    # is appended verbatim rather than dropped. Selected by COLUMN, not by
    # value: a value test cannot tell a genuinely new column from a known one
    # whose canonical form is written differently.
    consumed = consumed or set()
    extra = [f"{k}: {grids.flatten(v)}" for k, v in fields.items()
             if k not in consumed and len(grids.flatten(v)) > 2]
    if extra:
        bits.append(" ".join(extra))

    return " ".join(bits)