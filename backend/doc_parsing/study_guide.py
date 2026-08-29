from __future__ import annotations
import logging
import re
from typing import Iterator
from doc_parsing.models import Record
from funcs.rag.normalize import norm_text, norm_code, slugify
from .pdf_text import pdf_pages

log = logging.getLogger(__name__)

# FIX: the digit run was `\d{3}`, which requires EXACTLY three trailing digits.
# Every departmental code (ECE_ΑΚ701, ECE_Υ213) has three, but the Imperial
# College codes -- ECE_IMP01, ECE_IMP02, ECE_IMP03 -- have two, so they matched
# none of these patterns and were dropped by the parser without a word in the
# log. The eval asked about them directly ("Τι είναι τα μαθήματα ECE_IMP01...")
# and got "δεν διαθέτω πληροφορίες", and they were also the missing entries in
# every Ομάδα Α listing for the 9th semester.
#
# Written once and reused, because the same pattern was copy-pasted into four
# places here and three more modules -- which is how it came to be wrong in all
# of them at once.
# `ECE[_\s]\s*` rather than `ECE[_\s]`: the guide's own tables contain
# "ECE_ IMP02" and "ECE_ ΑΚ811" with a space after the underscore, so those
# rows matched nothing.
_CODE = r"ECE[_\s]\s*[A-ZΑ-Ω0-9]{1,4}\d{2,4}"

_SYLLABUS_HEAD = re.compile(rf"^\s*({_CODE})\s*,\s*(.+?)\s*$", re.M)
_SEM_TABLE = re.compile(r"^\s*(\d{1,2})\s*[ΟO]\s+ΕΞΑΜΗΝΟ\s*$", re.M)
# FIX: was `^\s*K?ΚΑΤΕΥΘΥΝΣΗ\s*$` -- anchored to a line containing that word and
# NOTHING else, so "ΚΑΤΕΥΘΥΝΣΗ: ΕΠΙΚΟΙΝΩΝΙΕΣ" and "ΚΑΤΕΥΘΥΝΣΗ ΥΠΟΛΟΓΙΣΤΕΣ" both
# missed and `track` stayed on its "Κορμός" default for the whole table. The
# name is now captured inline when it is on the same line, with the old
# look-at-the-next-lines behaviour kept as the fallback.
# Homoglyph-folded before matching, because page 59 of the guide writes the
# heading as "KAΤΕΥΘΥΝΣΗ" with a LATIN K (U+004B) and a LATIN A (U+0041) where
# every other page uses Greek Κ (U+039A) and Α (U+0391). Visually identical,
# different strings.
#
# That one heading is the whole of ΚΥΒΕΡΝΟΦΥΣΙΚΑ ΣΥΣΤΗΜΑΤΑ, the eighth
# specialisation: _TRACK never fired, so its courses inherited whatever track
# the previous page had set, the corpus knew seven specialisations instead of
# eight, and every row on pages 59-62 was filed under the wrong one.
#
# The stray `K?` prefix in the original pattern was someone half-noticing this
# -- it made "KΚΑΤΕΥΘΥΝΣΗ" match but not "KAΤΕΥΘΥΝΣΗ".
#
# funcs/identifiers.py already folds these exact characters for course codes;
# the same table applies here.
_LATIN_TO_GREEK = str.maketrans("ABEZHIKMNOPTYX", "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ")
_TRACK = re.compile(r"^\s*ΚΑΤΕΥΘΥΝΣΗ\s*:?\s*(.*?)\s*$", re.M)


def _track_match(line: str):
    """_TRACK, applied to the homoglyph-folded line."""
    return _TRACK.match(line.translate(_LATIN_TO_GREEK))
_PAGE_NO = re.compile(r"^\s*\d{1,3}\s*$", re.M)

# FIX: the Ομάδα Α / Ομάδα Β banner was not read at all. `table_fields.group_in`
# exists but only feeds the GENERIC table path, so curriculum_row records -- the
# ones every "ποια μαθήματα Ομάδας Α έχει η κατεύθυνση X" question needs --
# carried no group at all and those questions fell back to embedding similarity
# over the semester's whole course list. That is the superset-with-extras answer
# shape in the eval.
#
# Matched against norm_text(line), so accents and case are already folded, and
# both a bare "ΟΜΑΔΑ Α" and the "Α' ΟΜΑΔΑ" / "ΟΜΑΔΑ Α (ΥΠΟΧΡΕΩΤΙΚΑ)" variants
# are accepted. Latin A/B is accepted because the guide's capitals are mixed.
_GROUP = re.compile(
    r"^\s*(?:(?:ΜΑΘΗΜΑΤΑ\s+)?ΟΜΑΔΑ[ΣΑ]?\s*[:\-]?\s*([ΑΒAB])"
    r"|([ΑΒAB])['΄’]?\s+ΟΜΑΔΑ[ΣΑ]?)\b"
)
_GROUP_LETTER = {"A": "Α", "B": "Β"}   # Latin -> Greek, one spelling downstream
# FIX: the numeric group accepted `/` as an internal separator but not `+`, and
# the guide writes theory+lab hours as "3+3". On "ECE_ΒΚ801 ... 3+3  5  Εντεταλμένος
# Διδάσκων ή" the group matched just "3" and everything after it fell into the
# teachers capture, which then held the literal string
#
#     '+3   5   Εντεταλμένος Διδάσκων ή'
#
# That exact string came back in the eval answer for Έλεγχος και Ευστάθεια ΣΗΕ,
# so the corruption was reaching users verbatim. `*` is also accepted now: the
# Πρακτική Άσκηση row carries "4*" and the asterisk was being captured as the
# entire teachers field.
_NUM = r"\d+(?:[+/]\d+)*\*?"
# FIX: anchored `^(ECE...)` with no leading `\s*`, so ANY row the PDF indents
# was dropped. Measured on the real guide: 273 rows matched, 191 did not, and
# the indented ones are not a rare edge -- whole tables are laid out that way.
#
# The clearest single case is ECE_ΑΚ907. The guide holds two rows for it:
#
#   'ECE_ΑΚ907    Κβαντικοί Υπολογιστές  3  5'                      <- matched
#   '  ECE_ΑΚ907  Κβαντικοί Υπολογιστές  3  5  Σγάρμπας, Κουνάβης'  <- dropped
#
# The one carrying the teachers is the one with two leading spaces. So the
# corpus knew the course and not who teaches it, and "ποιος διδάσκει τους
# Κβαντικούς Υπολογιστές" answered from whatever else mentioned the name.
# Διπλωματική Εργασία and Πρακτική Άσκηση 9ου were lost entirely for the same
# reason.
#
# Verified against the real lines: 13 of 13 recovered, while a syllabus heading
# ("ECE_AK701, Θεωρία Πληροφορίας"), a bare code and a wrapped title fragment
# all still correctly fail to match.
_CURRICULUM_ROW = re.compile(
    rf"^\s*({_CODE})\s{{2,}}(.+?)\s{{2,}}"
    rf"((?:{_NUM}\s+){{1,5}}{_NUM}|{_NUM})\s*(\D.*)?$"
)

# Sanity bands. If a future edition of the guide breaks the layout, these fail
# loudly instead of silently producing a few hundred wrong records.
EXPECTED_SYLLABI = (80, 250)
EXPECTED_ROWS = (120, 500)
EXPECTED_SECTIONS = (15, 80)

# The contract ingestion.build_chunks reads. Same numbers as above, keyed by the
# kind they describe, so a health check needs no knowledge of this module.
#
# These are what tells us the guide's layout has changed under us: the parser
# still runs, still produces records, and the counts collapse.
EXPECTED = {
    "course_syllabus": EXPECTED_SYLLABI,
    "curriculum_row": EXPECTED_ROWS,
    "guide_section": EXPECTED_SECTIONS,
}

# Below this a section is unusually short and worth a log line, but it is still
# indexed. See the note in _parse_prose.flush().
MIN_SECTION_CHARS = 120


def _pages(path: str) -> list[str]:
    return pdf_pages(path, layout=True)


_GREEK_LOWER = "αβγδεζηθικλμνξοπρστυφχψωάέήίόύώϊϋΐΰς"


def _unwrap(block: str) -> str:
    """
    Re-join lines that `pdftotext` broke mid-sentence.

    The PDF hard-wraps prose at the page width, so one sentence arrives as four
    or five lines. Of the 1,335 line breaks in the guide's prose, 734 are wraps
    of this kind and 601 are real structure.

    Removing newlines outright is not an option: chunk_creation reads the line
    structure to find headings, tables, blank-line block boundaries and — since
    the κατευθύνσεις list — numbered list items. Flattening the text would undo
    all of it.

    So only a wrap is joined, and the test is deliberately narrow: the current
    line must not end on sentence punctuation, and the next must begin with a
    Greek LOWER-case letter. A list item, a table row, a heading and a new
    sentence all begin with a digit or a capital, so none of them can be
    swallowed. Checked against the two tables that cost us the most: the grading
    rows begin with digits and the past-president rows with dates, so neither
    joins.
    """
    out: list[str] = []
    for line in block.split("\n"):
        stripped = line.strip()
        if (out and stripped and out[-1]
                and out[-1][-1] not in ".:;!?·»)"
                and stripped[0] in _GREEK_LOWER
                and not re.match(r"^\d+[.)]\s", out[-1])):
            out[-1] = f"{out[-1]} {stripped}"
        else:
            out.append(stripped)
    return "\n".join(out)


def _clean(block: str) -> str:
    """
    Tidy a block of PROSE for indexing.

    Called only from _parse_syllabi and _parse_prose. Deliberately NOT applied
    to curriculum rows: `_CURRICULUM_ROW` separates columns on runs of two or
    more spaces, and `_title_continuation` / `_teacher_tail` locate the title
    and teacher columns by character offset. Normalising whitespace there would
    destroy the layout the row parser reads.

    `pdftotext -layout` pads every line out to the width of the widest line on
    the page and justifies text with extra inter-word spaces, so a prose record
    can arrive looking like:

        'Το προπτυχιακό πρόγραμμα  σπουδών  του Τμήματος δομείται ως εξής:      ...'
        '                                                                       '

    None of that padding survives usefully. It costs tokens (tiktoken charges
    for runs of spaces), it dilutes the embedding, and it makes the heading and
    table heuristics in chunk_creation behave differently depending on how wide
    the page happened to be.

    It also differs between Poppler builds -- the same PDF extracts padded on
    one machine and clean on another -- so normalising here makes the pipeline
    produce the same records everywhere.
    """
    block = _PAGE_NO.sub("", block)
    # Justification padding between words, and the leading/trailing padding on
    # every line. Indentation goes with it: nothing downstream reads it from a
    # prose block, and leaving a single collapsed space behind is worse than
    # removing it, because it makes otherwise identical lines compare unequal.
    block = "\n".join(re.sub(r"[ \t]{2,}", " ", line).strip()
                     for line in block.split("\n"))
    block = _unwrap(block)
    block = re.sub(r"\n{3,}", "\n\n", block)
    return block.strip()


def _tidy(s: str) -> str:
    """Collapse runs of whitespace and drop trailing table punctuation."""
    return re.sub(r"\s+", " ", s or "").strip().strip(" -–—:")


def _norm_head(s: str) -> str:
    """Heading key: fold dash variants so en/em dashes match hyphens."""
    return norm_text(re.sub(r"[\u2010-\u2015\u2212]", "-", s))


# --------------------------------------------------------------------------
# Boundary detection (was four hardcoded page constants)
# --------------------------------------------------------------------------

class Layout:
    def __init__(self, pages: list[str], norm_heads: dict[str, str]):
        syllabus_pages = [i for i, p in enumerate(pages, start=1)
                          if _SYLLABUS_HEAD.search(p)]
        curriculum_pages = [i for i, p in enumerate(pages, start=1)
                            if _SEM_TABLE.search(p)]
        if not syllabus_pages or not curriculum_pages:
            raise ValueError("could not locate syllabus or curriculum pages")

        self.curriculum_start = curriculum_pages[0]
        self.section_start = min(i for i in syllabus_pages
                                 if i > self.curriculum_start)
        self.curriculum_end = self.section_start - 1

        # A syllabus can run past the last page carrying an ECE_ heading.
        # Extend up to and including the page holding the next prose heading;
        # _cut_at_heading trims the body at that heading.
        last = max(syllabus_pages)
        end = last
        while end + 1 <= len(pages):
            end += 1
            if _page_has_heading(pages[end - 1], norm_heads):
                break
        self.section_end = end

        log.info("layout: curriculum %d-%d, syllabi %d-%d",
                 self.curriculum_start, self.curriculum_end,
                 self.section_start, self.section_end)


def _page_has_heading(page: str, norm_heads: dict[str, str]) -> bool:
    return any(_norm_head(l) in norm_heads and len(l.strip()) < 90
               for l in page.split("\n") if l.strip())


def _toc_headings(pages: list[str]) -> list[str]:
    toc = "\n".join(pages[1:3])
    heads = []
    for line in toc.split("\n"):
        m = re.match(r"^\s*(.+?)\s*\.{4,}\s*\d+\s*$", line)
        if m and len(m.group(1)) > 3:
            heads.append(m.group(1).strip())
    return heads


def _guess_year(head: list[str]) -> str:
    m = re.search(r"(20\d{2})\s*[-–]\s*(20\d{2})", "\n".join(head))
    return f"{m.group(1)}-{m.group(2)}" if m else ""


# --------------------------------------------------------------------------

def parse(path: str) -> Iterator[Record]:
    filename = path.split("/")[-1]
    pages = _pages(path)
    year = _guess_year(pages[3:])

    headings = _toc_headings(pages)
    norm_heads = {_norm_head(h): h for h in headings}
    layout = Layout(pages, norm_heads)

    counts = {"course_syllabus": 0, "curriculum_row": 0, "guide_section": 0}
    for rec in (list(_parse_syllabi(pages, filename, year, layout, norm_heads))
                + list(_parse_curriculum(pages, filename, year, layout))
                + list(_parse_prose(pages, filename, year, layout, norm_heads))):
        counts[rec.kind] = counts.get(rec.kind, 0) + 1
        yield rec

    for kind, band in (("course_syllabus", EXPECTED_SYLLABI),
                       ("curriculum_row", EXPECTED_ROWS),
                       ("guide_section", EXPECTED_SECTIONS)):
        if not band[0] <= counts[kind] <= band[1]:
            log.error("%s: %d %s records, expected %d-%d — layout may have changed",
                      filename, counts[kind], kind, *band)


def _cut_at_heading(raw: str, norm_heads: dict[str, str]) -> str:
    """Stop a syllabus body at the first prose heading (handles the last one)."""
    out = []
    for line in raw.split("\n"):
        if line.strip() and len(line.strip()) < 90 and _norm_head(line) in norm_heads:
            break
        out.append(line)
    return "\n".join(out)


def _parse_syllabi(pages, filename, year, layout, norm_heads) -> Iterator[Record]:
    span = pages[layout.section_start - 1: layout.section_end]
    body = "\n".join(f"<<<PAGE {i}>>>\n{p}"
                     for i, p in enumerate(span, start=layout.section_start))
    matches = list(_SYLLABUS_HEAD.finditer(body))

    # One pass over the page markers instead of a rescan per match.
    marks = [(m.start(), int(m.group(1)))
             for m in re.finditer(r"<<<PAGE (\d+)>>>", body)]

    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        raw = re.sub(r"<<<PAGE \d+>>>", "", body[m.end():end])
        raw = _cut_at_heading(raw, norm_heads)

        page = None
        for pos, no in marks:
            if pos > m.start():
                break
            page = no

        description = _clean(raw)
        if len(description) < 40:
            continue

        code = norm_code(m.group(1))
        title = re.sub(r"\s+", " ", m.group(2)).strip()
        yield Record(
            kind="course_syllabus",
            text=(f"Μάθημα {code} — {title}.\n"
                  f"Περιεχόμενο μαθήματος (Οδηγός Σπουδών {year}):\n{description}"),
            metadata={"kind": "course_syllabus", "course_code": code,
                      "course": title, "course_norm": norm_text(title),
                      "academic_year": year, "source_file": filename, "page": page},
            source_file=filename, page=page, natural_key=code,
        )


def _parse_curriculum(pages, filename, year, layout) -> Iterator[Record]:
    track = "Κορμός"
    group: str | None = None
    semester: int | None = None
    seen: set[tuple] = set()
    skipped = 0

    for pageno in range(layout.curriculum_start,
                        min(layout.curriculum_end, len(pages)) + 1):
        lines = pages[pageno - 1].split("\n")
        for idx, line in enumerate(lines):
            tm = _track_match(line)
            if tm:
                # Inline name first ("ΚΑΤΕΥΘΥΝΣΗ: ΕΠΙΚΟΙΝΩΝΙΕΣ"), then the old
                # look-ahead for the layout where the name sits on its own line.
                # Whitespace collapsed: the PDF pads track headings out to
                # the column width, and the raw value went straight into
                # metadata. The diagnostic printed
                #   'ΕΞΥΠΝΑ    ΔΙΚΤΥΑ   ΜΕ   ΑΠΕ-ΥΨΗΛΕΣ      ΤΑΣΕΙΣ'
                # which no question will ever contain, so the track filter
                # could not match it however the question was phrased.
                inline = _tidy(tm.group(1))
                if inline:
                    track = inline
                else:
                    nxt = [l.strip() for l in lines[idx + 1: idx + 3] if l.strip()]
                    if nxt:
                        track = _tidy(nxt[0])
                # A new track restarts the group listing.
                group = None
                continue
            gm = _GROUP.match(norm_text(line))
            if gm:
                letter = gm.group(1) or gm.group(2)
                group = _GROUP_LETTER.get(letter, letter)
                continue
            sm = _SEM_TABLE.match(line)
            if sm:
                semester = int(sm.group(1))
                # Ομάδα banners are scoped to the semester table they head, so a
                # new table must not inherit the previous one's group. Without
                # this every row after the first "ΟΜΑΔΑ Β" stays tagged Β.
                group = None
                continue
            rm = _CURRICULUM_ROW.match(line)
            if not rm or semester is None:
                continue

            # "ECE_ IMP02" -> "ECE_IMP02". norm_code collapses runs of space
            # and underscore to a single underscore, so this only has to remove
            # the space the table introduced between prefix and code.
            code = norm_code(re.sub(r"\s+", "", rm.group(1)))
            title = re.sub(r"\s+", " ", rm.group(2)).strip()
            title += _title_continuation(lines[idx + 1: idx + 4], rm.start(2))
            nums = rm.group(3).split()
            ects = nums[-1] if nums else ""
            hours = nums[:-1]

            # "4*" in the Πρακτική Άσκηση row. The asterisk marks a footnote the
            # table never resolves, so the number is reported but flagged --
            # the eval expects the value given with reservation, not silently
            # cleaned up into a confident "4".
            # The asterisk marks a footnote the table never resolves. It sits on
            # the NUMBER in some rows ("4*") and on the TITLE in others
            # ("Πρακτική Άσκηση *") -- the real guide uses the second form, so
            # checking only the number missed every occurrence of it.
            ects_note = ""
            if ects.endswith("*") or title.rstrip().endswith("*"):
                ects = ects.rstrip("*")
                title = title.rstrip(" *").strip()
                ects_note = ("η τιμή αναγράφεται με αστερίσκο στον πίνακα και "
                             "δεν επιβεβαιώνεται αλλού")
            hours = [h.rstrip("*") for h in hours]

            teacher_cell = _teacher_tail(
                rm.group(4) or "", lines[idx + 1: idx + 4],
                rm.start(4) if rm.group(4) is not None else None,
            )
            teachers = [x.strip() for x in re.split(r"[,/]", teacher_cell) if x.strip()]

            # A wrapped row that repeats its code on the next line.
            more_title, more_teachers = _code_continuation(
                code, rm, lines[idx + 1: idx + 3]
            )
            title += more_title
            teachers.extend(more_teachers)

            # Same course listed twice under one track/semester is a repeat,
            # not two rows. Previously both were emitted with an identical
            # natural_key and one silently overwrote the other on upsert.
            # `group` is part of the identity, not just a label: the same course
            # is Ομάδα Α under one track and Ομάδα Β under another (ECE_ΑΚ705 is
            # both), and collapsing those two rows loses the distinction the
            # question actually turns on.
            fingerprint = (code, semester, track, group, ects, "/".join(hours))
            if fingerprint in seen:
                skipped += 1
                continue
            seen.add(fingerprint)

            group_phrase = f" Ανήκει στην Ομάδα {group}." if group else ""
            key = f"{code}-s{semester}-{slugify(track, 40)}"
            if group:
                key = f"{key}-om{slugify(group, 4)}"

            metadata = {"kind": "curriculum_row", "course_code": code,
                        "course": title, "course_norm": norm_text(title),
                        "semester": semester, "track": track, "ects": ects,
                        "hours": "/".join(hours), "teachers": teachers,
                        "academic_year": year, "source_file": filename,
                        "page": pageno}
            if group:
                metadata["group"] = group
            if ects_note:
                metadata["ects_note"] = ects_note

            yield Record(
                kind="curriculum_row",
                text=(f"Το μάθημα {code} «{title}» διδάσκεται στο {semester}ο εξάμηνο "
                      f"(κατεύθυνση: {track}) του προγράμματος σπουδών {year}."
                      f"{group_phrase} "
                      f"Πιστωτικές μονάδες ECTS: {ects}"
                      + (f" ({ects_note})" if ects_note else "") + ". "
                      f"Ώρες (διδασκαλία/ασκήσεις/εργαστήριο): {'/'.join(hours) or '—'}. "
                      f"Διδάσκοντες: {', '.join(teachers) or '—'}."),
                metadata=metadata,
                source_file=filename, page=pageno,
                natural_key=key,
            )
    if skipped:
        log.info("%s: skipped %d duplicate curriculum rows", filename, skipped)


# A line that opens with a course code, used to spot a wrapped row that repeats
# its own code on the next line.
_ROW_CODE = re.compile(rf"^\s*({_CODE})(?=\s|$)")


def _code_continuation(code: str, rm: re.Match, following: list[str]
                       ) -> tuple[str, list[str]]:
    """
    Absorb a wrapped row that repeats its code instead of indenting.

    Four rows in the guide wrap like this, and because the tail line starts with
    ECE_ it is neither a row of its own (no numbers) nor something
    _title_continuation will touch (it breaks on any line matching ECE_):

        ECE_ΔΚ701   Έλεγχος Γραμμικών Συστημάτων   3   5   Αλεξανδρίδης
        ECE_ΔΚ701   στο Χώρο Κατάστασης
                    ^ the rest of the title, dropped

        ECE_ΒΚ904   Τεχνολογία Ηλεκτρικών Μονώσεων  3  5
        ECE_ΒΚ904                                       Σβάρνας
                                                        ^ the teacher, dropped

    Each fragment is assigned by COLUMN, not by guessing: a segment starting
    near the title column continues the title, one starting near the teacher
    column continues the teachers. Column is the only signal that separates
    "στο Χώρο Κατάστασης" from "Σβάρνας", since both are bare Greek words.

    Only fires when the following line carries the SAME code, so it cannot
    swallow the next course.
    """
    title_col = rm.start(2)
    teacher_col = rm.start(4) if rm.group(4) is not None else None

    title_extra: list[str] = []
    teacher_extra: list[str] = []

    for line in following:
        m = _ROW_CODE.match(line)
        if not m:
            break
        if norm_code(re.sub(r"\s+", "", m.group(1))) != code:
            break
        if _CURRICULUM_ROW.match(line):
            break            # a complete row of its own, not a continuation

        for seg in re.finditer(r"\S+(?:[ ]\S+)*", line[m.end(1):]):
            position = m.end(1) + seg.start()
            text = seg.group(0).strip()
            if not text:
                continue
            if teacher_col is not None:
                near_teacher = abs(position - teacher_col) <= abs(position - title_col)
            else:
                # No teacher column on the base row: anything far to the right
                # of the title is a name rather than more title.
                near_teacher = position - title_col > 45
            (teacher_extra if near_teacher else title_extra).append(text)

    return (" " + " ".join(title_extra)) if title_extra else "", teacher_extra


def _teacher_tail(raw: str, following: list[str], teacher_col: int | None,
                  slack: int = 8, max_lines: int = 3) -> str:
    """
    The teacher cell reassembled across the lines the table wrapped it over.

    Three separate wraps occur in the guide, and each loses a real name:

        ECE_ΓΚ909   'Κοσμόπουλος, Ψαράκης,'   +  'Κοσμαδάκης'
        ECE_ΓΚ906   'Θεοδωρίδης,'             +  '(Δ+Ε)        Παλιουράς'
        ECE_ΒΚ902   'Εντεταλμένος Διδάσκων ή' +  'Ακαδημαϊκός Υπότροφος'
                                              +  'ή Αλεξανδρίδης,'

    Two things the earlier version got wrong. The continuation line often
    carries a wrapped TITLE as well, so only the part of the line at or after
    the teacher column may be taken -- otherwise "(Δ+Ε)" is read as a name. And
    a wrap can run over more than one line, so one lookahead is not enough.

    Returns the joined cell; the caller splits it as it would the original, so
    a trailing comma stops mattering.
    """
    raw = (raw or "").rstrip()
    parts = [raw]

    def unfinished(s: str) -> bool:
        return s.rstrip().endswith(",") or bool(re.search(r"\b(ή|η|και)$", s.rstrip()))

    def continues(s: str) -> bool:
        return bool(re.match(r"^(ή|και)\b", s.strip()))

    for line in following[:max_lines]:
        if not line.strip() or _CURRICULUM_ROW.match(line) or re.match(r"^\s*ECE[_\s]", line):
            break
        segment = (line[max(0, teacher_col - slack):] if teacher_col is not None
                   else line).strip()
        if not segment:
            break
        if not (unfinished(parts[-1]) or continues(segment)):
            break
        parts.append(segment)

    return " ".join(x for x in parts if x)


def _title_continuation(following, title_col, slack=4) -> str:
    extra = []
    for line in following:
        if not line.strip():
            break
        indent = len(line) - len(line.lstrip())
        if abs(indent - title_col) > slack:
            break
        if re.search(rf"{_CODE}|\d+\s{{2,}}\d+|ECTS", line):
            break
        extra.append(line.strip())
    return (" " + " ".join(extra)) if extra else ""


def _parse_prose(pages, filename, year, layout, norm_heads) -> Iterator[Record]:
    # The syllabus block ends mid-page, so prose resumes on section_end itself.
    # Lines before that page's heading are discarded (current is None) since
    # _parse_syllabi already captured them.
    prose_pages = (list(range(3, layout.curriculum_start))
                   + list(range(layout.section_end, len(pages) + 1)))

    current: str | None = None
    part: str | None = None
    buf: list[str] = []
    start_page = prose_pages[0] if prose_pages else 1
    last_content_page = start_page

    def flush():
        nonlocal part
        if current is None:
            return None
        body = _clean("\n".join(buf))
        # A heading with no body of its own is a part divider (e.g.
        # "Φοιτητικά Θέματα" immediately above its first real section).
        # Record it as the parent of what follows instead of dropping it.
        #
        # FIX: the threshold was 120 characters, which DISCARDS a short section
        # rather than shortening it -- the text never reaches the index and
        # nothing logs that it existed. A divider is a heading with an EMPTY
        # body; a heading with 80 characters under it is a short section, and
        # the grading scale
        #
        #     5,0 - 6,49 = ΚΑΛΩΣ / 6,50 - 8,49 = ΛΙΑΝ ΚΑΛΩΣ / 8,50 - 10,0 = ΑΡΙΣΤΑ
        #
        # is 78 characters. Wherever a boundary puts a table like that in a
        # section of its own, the whole thing vanished. The smallest genuine
        # section in the current parse is 368 characters, so nothing legitimate
        # is close to the old cut-off -- it only ever fired on content a
        # boundary shift had isolated.
        if not body:
            part = current
            return None
        if len(body) < MIN_SECTION_CHARS:
            log.info("%s: section %r has only %d chars; keeping it anyway",
                     filename, current, len(body))
        return Record(
            kind="guide_section",
            text=f"Οδηγός Σπουδών {year} — {current}\n\n{body}",
            metadata={"kind": "guide_section", "section": current, "part": part,
                      "academic_year": year, "source_file": filename,
                      "page": start_page, "page_end": max(last_content_page, start_page)},
            source_file=filename, page=start_page,
            natural_key=f"{slugify(current)}-p{start_page}",
        )

    prev = None
    for pageno in prose_pages:
        if pageno > len(pages):
            break
        # Prose runs in two blocks with the syllabi in between. Without this,
        # the buffer carried across the gap and syllabus spillover on the
        # resume page was appended to a section ~90 pages earlier.
        if prev is not None and pageno != prev + 1:
            rec = flush()
            if rec:
                yield rec
            current, buf = None, []
        prev = pageno

        for line in pages[pageno - 1].split("\n"):
            key = _norm_head(line)
            if key and key in norm_heads and len(line.strip()) < 90:
                rec = flush()
                if rec:
                    yield rec
                current = norm_heads[key]
                buf = []
                start_page = pageno
                last_content_page = pageno
            elif current is not None:
                buf.append(line)
                if line.strip():
                    last_content_page = pageno

    rec = flush()
    if rec:
        yield rec