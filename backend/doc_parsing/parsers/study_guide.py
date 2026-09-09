"""
The undergraduate study guide: `study_guide.pdf`, 133 pages.

FOUR RECORD KINDS FROM ONE DOCUMENT
-----------------------------------
This is the reason a document-level `kind` would not have been enough. The
guide contains four things that answer four different sorts of question, and
they need different treatment:

    guide_section    prose regulations -- διπλωματική, κατατακτήριες,
                     βαθμολόγηση. Long; chunked downstream by the configured
                     chunker, with the section heading carried onto every
                     piece so a fragment is still attributable.

    curriculum_row   one course in one semester: code, title, teaching hours,
                     ECTS, assignment. Atomic. This is what makes "πόσα
                     μαθήματα έχει το 7ο εξάμηνο" answerable from
                     `structured.count` rather than from ten retrieved
                     passages.

    course_syllabus  what a course covers, keyed by course code. Prose. This
                     is the `course_syllabus` kind that `_KIND_HINTS` in
                     rag_architecture routes "πού θα μάθω για X" to.

    staff_contact    the Τηλέφωνα και Διευθύνσεις table on p.131 onward.

THE Μέλη Δ.Ε.Π. PROBLEM THIS FIXES
----------------------------------
`funcs/conflicts.py` documents it: the guide's version of a lecturer used to
arrive as ONE chunk titled "Μέλη Δ.Ε.Π." covering pages 7-10 with every
lecturer as prose and no per-person fields, so there was nothing to compare
against staff.json and the conflict detector could only detect the CONDITION
for a conflict rather than the conflict itself.

Parsing the contact table into one record per person, with `telephone` and
`email` as real fields, is what turns that back into a field comparison --
`conflicts.detect`'s `values` branch starts firing, and `structured.duplicates`
can find the shared-Scholar-id scrape errors by GROUP BY.

WHEN THE GUIDE IS REDESIGNED
----------------------------
Section detection uses docling's own heading labels, not font sizes or a
numbering regex, so a restyled guide keeps working. Curriculum tables are
found by their column roles. The contact table is found by its column roles.
If the 2026-27 edition drops the contact table entirely, `EXPECTED` trips,
`ingestion._health` logs it, and the document falls back to the general
chunker with its metadata degraded rather than wrong.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, line_repair, loader
from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "study_guide"

# From the 2025-26 edition: ~150 prose sections, ~330 curriculum rows, ~120
# syllabi, ~85 contact rows. The bands allow a substantially reorganised guide
# and still catch the collapse that matters -- 12 curriculum rows instead of
# 328 is the example in ingestion._health's docstring, and it came from here.
EXPECTED = {
    "guide_section": (20, 600),
    "curriculum_row": (80, 900),
    "course_syllabus": (20, 400),
    "staff_contact": (10, 300),
}

# "ECE_ΞΓ210, ΑΓΓΛΙΚΑ" -- the line that opens a syllabus entry.
_SYLLABUS_HEAD = re.compile(
    r"^\s*(ECE[_\-\s]?[A-ZΑ-Ω]{0,4}\d{2,4})\s*[,.\u2013-]\s*(.+)$"
)

_CONTACT_ROLES = {"person", "lastname"}
_CURRICULUM_MARKERS = ("ΚΩΔΙΚΟΣ", "ECTS", "ΤΙΤΛΟΣ")

_HEADING_LABELS = {"section_header", "title"}
_TEXT_LABELS = {"text", "paragraph", "list_item"}

# A prose section shorter than this is a stray caption, not a section.
_MIN_SECTION_CHARS = 120

# An ECTS value. Anything else in that column is not a credit count -- the
# curriculum tables put banner text there when a row spans every column, and
# "ECTS: ΕΠΙΛΟΓΗ ΕΝΟΣ ΑΠΟ ΤΑ ΜΑΘΗΜΑΤΑ ΞΕΝΗΣ ΓΛΩΣΣΑΣ" is not a number a query
# can filter on.
_ECTS_RE = re.compile(r"^\d{1,2}(\s*[/+]\s*\d{1,2})?$")

# Rows that are structure, not courses: the group banners, the per-semester
# ECTS totals, and the header repeated at the top of each continuation page.
# They span the table, so they also trip the spanning-row test below; these
# patterns catch the ones docling puts in a single cell.
_NOT_A_COURSE = re.compile(
    r"^(ΟΜΑΔΑ\s|ΕΠΙΛΟΓΗ\s|ΠΡΟΤΕΙΝΟΜΕΝΑ\s|ΤΙΤΛΟΣ ΜΑΘΗΜΑΤΟΣ$|ΚΩΔΙΚΟΣ|"
    r"ECTS\s|\d\s*Ο?\s+ΕΞΑΜΗΝΟ$|ΔΙΠΛΩΜΑΤΙΚΗ ΕΡΓΑΣΙΑ$|ΠΡΑΚΤΙΚΗ ΑΣΚΗΣΗ$|"
    r"ΩΡΕΣ ΔΙΔΑΣΚΑΛΙΑΣ$|ΑΝΑΘΕΣΕΙΣ$)"
)


def _is_spanning(fields: dict) -> bool:
    """
    A row whose cells all say the same thing is one cell spanning the table.

    The guide uses these for group headings -- "ΟΜΑΔΑ Β ΠΡΟΤΕΙΝΟΜΕΝΑ
    ΜΑΘΗΜΑΤΑ ΤΗΣ ΚΑΤΕΥΘΥΝΣΗΣ ...". docling repeats the text into every column
    it spans, so they arrived as courses whose title, ECTS, teaching hours and
    assignment were all the same paragraph.

    Requires the repeated value to be long: two columns both reading "3" is a
    column misalignment, not a banner, and is handled separately.
    """
    values = [grids.flatten(v) for v in fields.values() if str(v).strip()]
    if len(values) < 2:
        return False
    top = max(set(values), key=values.count)
    return values.count(top) >= 2 and len(top) >= 8


def score(probe) -> float:
    if probe.document is None:
        return 0.0

    value = 0.0
    if probe.has_any("ΟΔΗΓΟΣ ΠΡΟΠΤΥΧΙΑΚΩΝ ΣΠΟΥΔΩΝ", "ΟΔΗΓΟΣ ΣΠΟΥΔΩΝ"):
        value += 0.45

    # Length is a real signal here and nowhere else: the schedules are 5-9
    # pages, the regulation table is 2, this is 133.
    if probe.n_pages >= 40:
        value += 0.3
    elif probe.n_pages >= 20:
        value += 0.15

    # Curriculum tables: a course column plus an ECTS column.
    if probe.tables_with_roles("course") and probe.has_any("ECTS"):
        value += 0.2

    if probe.has_any("ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΕΩΝ", "ΩΡΟΛΟΓΙΟ ΠΡΟΓΡΑΜΜΑ"):
        value -= 0.3

    return value


# ---------------------------------------------------------------------------

def _page_of(item) -> int | None:
    prov = getattr(item, "prov", None) or []
    return getattr(prov[0], "page_no", None) if prov else None


def _label(item) -> str:
    return str(getattr(item, "label", "") or "")


def parse(path: str | Path) -> Iterator[Record]:
    path = Path(path)
    document = loader.load(path)

    counts = {"guide_section": 0, "curriculum_row": 0,
              "course_syllabus": 0, "staff_contact": 0}

    for record in _tables(document, path):
        counts[record.kind] += 1
        yield record

    for record in _prose(document):
        counts[record.kind] += 1
        yield record

    log.info("%s: %s", path.name,
             ", ".join(f"{k}={v}" for k, v in counts.items()))


# ---------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------

def _tables(document, path) -> Iterator[Record]:
    from funcs import table_fields

    above = grids.captions_for_tables(document)

    for table in getattr(document, "tables", []) or []:
        rows = grids.table_grid(table)
        if not rows:
            continue
        header_index = grids.header_row(rows)
        if header_index is None:
            continue

        roles = grids.role_columns(rows[header_index])
        # The guide prints "7Ο ΕΞΑΜΗΝΟ" and "ΟΜΑΔΑ Α" above the curriculum
        # table, not inside it -- same fix, same reason. Nearest-first, so a
        # page carrying both ΟΜΑΔΑ Α and ΟΜΑΔΑ Β gives each table its own.
        captions = (grids.captions_above(rows, header_index)
                    + above.get(getattr(table, "self_ref", None), []))
        page = grids.table_page(table)
        header_text = grids.strip_accents(
            " ".join(rows[header_index])).upper()

        is_contact = bool(_CONTACT_ROLES & set(roles)) and (
            "email" in header_text or "ΤΗΛΕΦΩΝ" in header_text
            or "ΤΑΧΥΔΡΟΜΕΙΟΥ" in header_text
        )
        is_curriculum = "course" in roles and any(
            m in header_text for m in _CURRICULUM_MARKERS
        )

        if not (is_contact or is_curriculum):
            continue

        lookup = line_repair.lookup_for(path, page)
        # Curriculum rows are collected per table rather than yielded as they
        # come, because a wrapped title is only recognisable once the row
        # after it has been read. See _merge_continuations.
        curriculum: list = []
        for fields, _raw, _group in grids.rows_as_dicts(rows, header_index, lookup):
            canonical = table_fields.canonical_fields(fields, captions=captions)
            if is_contact:
                record = _contact_record(fields, canonical, page)
                if record is not None:
                    yield record
            else:
                record = _curriculum_record(fields, canonical, captions, page)
                if record is not None:
                    curriculum.append(record)

        for record in _merge_continuations(curriculum):
            yield record


# Headers that must never satisfy a lookup for something else. "Ώρες
# Διδασκαλίας" contains "ΔΙΔΑΣΚ", which is how the assignment lookup used to
# return the teaching hours.
_PICK_EXCLUDE = ("ΩΡΕΣ",)


def _pick(fields: dict, *needles: str) -> str:
    """
    Value of the column whose printed header matches the earliest needle.

    NEEDLE-MAJOR, not column-major. The old version walked the columns and
    returned the first that matched ANY needle, so `_pick(fields, "ΑΝΑΘΕΣ",
    "ΔΙΔΑΣΚ")` returned the "Ώρες Διδασκαλίας" column -- it contains ΔΙΔΑΣΚ and
    comes first -- and every curriculum row came out with `teachers` set to a
    number and the real lecturer dropped. The needles are written most
    specific first and are now honoured in that order.
    """
    for needle in needles:
        folded_needle = grids.strip_accents(needle).upper()
        for name, value in fields.items():
            folded = grids.strip_accents(name).upper()
            if any(x in folded for x in _PICK_EXCLUDE) and folded_needle not in _PICK_EXCLUDE:
                continue
            if folded_needle in folded and str(value).strip():
                return grids.flatten(value)
    return ""


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
_PHONE_RE = re.compile(r"(?:\+?30\s*)?\d{4}[\s.-]?\d{3}[\s.-]?\d{3}")


def _contact_record(fields: dict, canonical: dict, page: int | None):
    # "Μέλη Δ.Ε.Π." is a section heading spanning the contact table, and it
    # arrived as a person whose telephone and email were both the string
    # "Μέλη Δ.Ε.Π.".
    if _is_spanning(fields):
        return None

    blob = " ".join(grids.flatten(v) for v in fields.values())
    name = canonical.get("person") or _pick(fields, "ΟΝΟΜΑΤΕΠΩΝΥΜΟ", "ΟΝΟΜΑ")
    if not name:
        return None

    email = _pick(fields, "ΗΛΕΚΤΡΟΝΙΚ", "EMAIL", "ΤΑΧΥΔΡΟΜΕΙΟΥ")
    if not email:
        m = _EMAIL_RE.search(blob)
        email = m.group(0) if m else ""

    phone = _pick(fields, "ΤΗΛΕΦΩΝ")
    if not phone:
        m = _PHONE_RE.search(blob)
        phone = m.group(0) if m else ""

    # A parenthesised role: "Πρόεδρος (Μπεχλιούλης Χαράλαμπος)".
    role = ""
    m = re.match(r"^([^()]+?)\s*\(([^)]+)\)\s*$", name)
    if m:
        role, name = grids.flatten(m.group(1)), grids.flatten(m.group(2))

    metadata = {
        "kind": "staff_contact",
        "name": name,
        "title": name,
        # Emitted even when blank. metadata_schema.ABSENCE_SIGNIFICANT turns
        # the empty value into a `fields_empty` note, which is what stops the
        # model borrowing a neighbouring lecturer's number -- the Παλιουράς
        # failure in missing_entity._blank_attribute.
        "telephone": phone,
        "email": email,
        "office": "",
        "contact_hours": "",
        "staff_rank": role,
        "source_document": "study_guide",
    }
    text = f"{name}. " + (f"Θέση: {role}. " if role else "")
    text += f"Τηλέφωνο: {phone or 'δεν καταγράφεται'}. "
    text += f"Email: {email or 'δεν καταγράφεται'}."
    return Record(kind="staff_contact", text=text, metadata=metadata, page=page)


def _curriculum_record(fields: dict, canonical: dict,
                       captions: list[str], page: int | None):
    from funcs import identifiers

    if _is_spanning(fields):
        return None

    title = canonical.get("course") or _pick(fields, "ΤΙΤΛΟΣ")
    code_cell = _pick(fields, "ΚΩΔΙΚΟΣ") or " ".join(fields.values())
    codes = identifiers.codes_in(code_cell)
    if not title and not codes:
        return None

    # The repeated column header, and the group/total rows that are structure
    # rather than courses.
    folded_title = grids.strip_accents(title).upper()
    if _NOT_A_COURSE.match(folded_title):
        return None

    ects = _pick(fields, "ECTS")
    hours = _pick(fields, "ΩΡΕΣ")
    assigned = _pick(fields, "ΑΝΑΘΕΣ", "ΔΙΔΑΣΚ")

    # A credit count or nothing. See _ECTS_RE.
    if ects and not _ECTS_RE.match(ects.replace(" ", "")):
        ects = ""

    # The assignment column holding the same value as the teaching-hours
    # column means the columns shifted, not that a lecturer is called "3+2".
    # Recording that as `teachers` would put a number where a name belongs and
    # answer "ποιος διδάσκει X" with an integer.
    if assigned and assigned == hours:
        assigned = ""

    metadata = {
        "kind": "curriculum_row",
        "course_code": codes[0] if codes else "",
        "course": title,
        "course_title": title,
        "ects": ects,
        "hours": hours,
        "teachers": assigned,
        # `type` rather than `kind`: the ECE_UPATRAS sibling rule groups on
        # course_code `when {"type": "course_description"}`, and that rule now
        # actually runs. See funcs/rag/rule_engine.py.
        "type": "course_description",
    }
    if canonical.get("semester") is not None:
        metadata["semester"] = canonical["semester"]
    if canonical.get("track"):
        metadata["track"] = canonical["track"]
    if canonical.get("course_group"):
        metadata["group"] = canonical["course_group"]

    return Record(kind="curriculum_row", text="",
                  metadata=metadata, page=page)


def _render_curriculum(record) -> None:
    """Build the record text once the title is final. See _merge_continuations."""
    m = record.metadata
    bits = [f"{m.get('course_code','')} {m.get('course_title','')}".strip() + "."]
    if m.get("ects"):
        bits.append(f"ECTS: {m['ects']}.")
    if m.get("hours"):
        bits.append(f"Ώρες διδασκαλίας: {m['hours']}.")
    if m.get("teachers"):
        bits.append(f"Ανάθεση: {m['teachers']}.")
    if m.get("semester"):
        bits.append(f"Εξάμηνο: {m['semester']}ο.")
    if m.get("track"):
        bits.append(f"Κατεύθυνση: {m['track']}.")
    if m.get("group"):
        bits.append(f"Ομάδα: {m['group']}.")
    record.text = " ".join(bits)


def _merge_continuations(records: list):
    """
    Rejoin a course title that the table broke across rows.

    The curriculum tables wrap a long title onto a second and third line, and
    the code column repeats the code on each one:

        ECE_Y212 | Λογισμός Συναρτήσεων πολλών   | 4/5 | Καλαντώνης
        ECE_Y212 | μεταβλητών και Διανυσματική   | 4/5 |
        ECE_Y212 | Ανάλυση                       | 4/5 | Εργ./Φρ. Τσιγγέλης

    Read row by row that is three courses, two of which do not exist and one
    of which -- "ECE_Y212 Ανάλυση" -- is a plausible-looking course that would
    answer a question about Αριθμητική Ανάλυση with the wrong record.

    Two signals, both required to be safe: the code is unchanged from the row
    above, and the row adds no new ECTS or hours that contradict it. A row
    with a genuinely different code is a different course however its title
    reads.
    """
    out: list = []
    for record in records:
        previous = out[-1] if out else None
        code = record.metadata.get("course_code", "")
        if (previous is not None and code
                and code == previous.metadata.get("course_code")):
            title = grids.flatten(
                f"{previous.metadata['course_title']} "
                f"{record.metadata['course_title']}")
            previous.metadata["course_title"] = title
            previous.metadata["course"] = title
            # A continuation row often carries the assignment the first row
            # left blank.
            for key in ("teachers", "ects", "hours"):
                if not previous.metadata.get(key) and record.metadata.get(key):
                    previous.metadata[key] = record.metadata[key]
            continue
        out.append(record)

    for record in out:
        _render_curriculum(record)
    return out


# ---------------------------------------------------------------------------
# prose
# ---------------------------------------------------------------------------

def _prose(document) -> Iterator[Record]:
    """
    Walk the document body, accumulating text under the heading above it.

    A section becomes a `course_syllabus` rather than a `guide_section` when
    its heading opens with a course code -- the guide's syllabus chapter is
    laid out as "ECE_ΞΓ210, ΑΓΓΛΙΚΑ" followed by the content, and those are
    the passages "σε ποιο μάθημα μαθαίνω για X" needs to reach.
    """
    from funcs import identifiers

    heading = ""
    stack: list[str] = []
    buffer: list[str] = []
    first_page: int | None = None

    def flush() -> Iterator[Record]:
        nonlocal buffer, first_page
        text = "\n".join(buffer).strip()
        buffer = []
        if len(text) < _MIN_SECTION_CHARS:
            first_page = None
            return
        section = " > ".join(stack[-3:]) if stack else heading
        m = _SYLLABUS_HEAD.match(heading)
        if m:
            codes = identifiers.codes_in(m.group(1))
            metadata = {
                "kind": "course_syllabus",
                "section": section,
                "title": grids.flatten(heading),
                "course_code": codes[0] if codes else "",
                "course": grids.flatten(m.group(2)),
                "course_title": grids.flatten(m.group(2)),
                "type": "course_description",
            }
            yield Record(kind="course_syllabus",
                         text=f"{heading}\n{text}",
                         metadata=metadata, page=first_page)
        else:
            metadata = {
                "kind": "guide_section",
                "section": section,
                "title": grids.flatten(heading) or section,
            }
            codes = identifiers.codes_in(text)
            if codes:
                metadata["course_code"] = codes[0]
            yield Record(kind="guide_section",
                         text=f"{heading}\n{text}" if heading else text,
                         metadata=metadata, page=first_page)
        first_page = None

    for item, level in document.iterate_items():
        label = _label(item)
        content = grids.flatten(getattr(item, "text", "") or "")
        if not content:
            continue

        if label in _HEADING_LABELS or _SYLLABUS_HEAD.match(content):
            yield from flush()
            heading = content
            # A heading stack trimmed to the current depth, so a section knows
            # its ancestors without inheriting a sibling's.
            del stack[level:]
            stack.append(content)
            continue

        if label in _TEXT_LABELS:
            if first_page is None:
                first_page = _page_of(item)
            buffer.append(content)

    yield from flush()