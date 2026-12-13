"""
Weekly class timetables: `earino202526.pdf` and
`Ωρολόγιο_πρόγραμμα_..._χειμερινού_εξαμήνου_2025-26_v3.pdf`.

ONE RECORD PER COURSE, NOT PER HOUR
-----------------------------------
The table is a grid of hour cells, and the obvious parse is one record per
cell. That is wrong for every question a student actually asks. A three-hour
lecture occupies three cells, so "πότε έχω Ευφυή Έλεγχο" retrieved three
near-identical passages saying 13:00-14:00, 14:00-15:00 and 15:00-16:00, and
the answer to "τι ώρα" was whichever fragment ranked first. A course taught on
two days produced records that did not know about each other at all.

So the unit is the COURSE, within one semester and κατεύθυνση: consecutive
hours on the same day collapse into one span, and every span the course
occupies is listed in a single record. `kind` is `timetable_course`.

The per-hour information is not lost -- each span keeps its day, its clock
times, its room and whether it is a lecture, a φροντιστήριο or a lab -- but it
is now in one passage the model can read as a schedule rather than five it has
to reconcile.

A DIFFERENT TABLE SHAPE FROM THE EXAM SCHEDULE
----------------------------------------------
The exam schedule is a record table: one row per exam, one column per
attribute. This is a MATRIX: rows are hour slots, columns are weekdays, and
the information is in the cell.

    Ώρα   | Δευτέρα                  | Τρίτη | ...
    9-10  | ΗΛΕΚΤΡΙΚΑ ΚΥΚΛΩΜΑΤΑ Ι    |       |
          | ΜΠΕΧΛΙΟΥΛΗΣ (ΒΑ)         |       |

So the column HEADER is data (which day), not a role. `grids.role_columns`
finds nothing useful here and is not used; the weekday columns are found by
matching header cells against the weekday names, which is the same
header-driven principle applied to a different axis.

WHAT IS AND IS NOT EXTRACTED FROM A CELL
----------------------------------------
Extracted, because each has an unambiguous marker:

    room          the parenthesised tail, "(ΒΑ)", "(ΗΛ3-ΗΛ4)"
    session_type  a lone Φ (φροντιστήριο) or Ε/E (εργαστήριο) token; absent
                  means a lecture
    day, time     the row and column the cell sits in
    semester      the banner above the table
    track, group  the banner, when it names one

Deliberately NOT extracted with confidence: which part of the cell is the
course and which is the lecturer. Both are printed in capitals with no
separator, and "ΤΕΧΝΙΚΗ ΜΗΧΑΝΙΚΗ ΠΟΛΥΖΑΚΗΣ" gives a parser no signal that
ΠΟΛΥΖΑΚΗΣ is a person. A guess here produces a wrong teacher attributed to a
real course, which is the exact failure `funcs/conflicts.py` exists to warn
about and `missing_entity.py` exists to catch -- and unlike those, it would be
baked into the index where neither can see it.

The conservative rule below only claims `teachers` when the LAST line of the
cell, after the room is stripped, is a short all-capitals run. That matches
the layout the department actually uses without inventing anything when it
does not. The full cell text is always preserved verbatim, so the model can
still answer from it and the reader can see what the timetable says.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterator

from doc_parsing import grids, line_repair, loader
from doc_parsing.records import Record

log = logging.getLogger(__name__)

KIND = "weekly_timetable"

# Two timetables, nine and eleven tables. The cells collapse to roughly one
# record per course per κατεύθυνση, so the band is far below the old per-cell
# count -- which is exactly the point.
EXPECTED = {"timetable_course": (15, 600)}

# Ordering for the printed schedule. A course taught on Monday and Thursday
# should read in that order however docling ordered the columns.
_DAY_ORDER = {day: index for index, day in enumerate(
    ("ΔΕΥΤΕΡΑ", "ΤΡΙΤΗ", "ΤΕΤΑΡΤΗ", "ΠΕΜΠΤΗ", "ΠΑΡΑΣΚΕΥΗ",
     "ΣΑΒΒΑΤΟ", "ΚΥΡΙΑΚΗ"))}

_WEEKDAYS = ("ΔΕΥΤΕΡΑ", "ΤΡΙΤΗ", "ΤΕΤΑΡΤΗ", "ΠΕΜΠΤΗ", "ΠΑΡΑΣΚΕΥΗ",
             "ΣΑΒΒΑΤΟ", "ΚΥΡΙΑΚΗ")

# `_weekday_in_cell` returns the accent-stripped form it matches on, which is
# what the `day` metadata should hold -- a filter must not depend on whether
# the document accented its headers. Rendering that form back into a sentence
# with .title() printed "Δευτερα", misspelt, in the passage the model quotes.
_DAY_LABEL = {
    "ΔΕΥΤΕΡΑ": "Δευτέρα", "ΤΡΙΤΗ": "Τρίτη", "ΤΕΤΑΡΤΗ": "Τετάρτη",
    "ΠΕΜΠΤΗ": "Πέμπτη", "ΠΑΡΑΣΚΕΥΗ": "Παρασκευή", "ΣΑΒΒΑΤΟ": "Σάββατο",
    "ΚΥΡΙΑΚΗ": "Κυριακή",
}

_SLOT_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*[-–—]\s*(\d{1,2})(?::(\d{2}))?\s*$")
# Trailing junk after the closing bracket is allowed: one cell of the spring
# timetable reads "... ΜΠΕΧΛΙΟΥΛΗΣ (ΒΑ)]" with a stray bracket, and requiring
# ")" to end the line left the room unparsed AND the lecturer glued to the
# course, so that cell became a third copy of a course that already had two.
_ROOM_TAIL_RE = re.compile(r"\(([^)]{1,40})\)[\s\]\.,;:]*$")
# Some timetable editions print computer-lab / department venues without
# parentheses, e.g. "ΤΕΧΝΙΚΟ ΣΧΕΔΙΟ Ε ΚΥΠΕΣ Ι,II" and lecturer lines that
# end in "Ε Τ&Τπ".  Those strings are location/session annotations, never part
# of the academic subject name.  Strip them before teacher/title inference so
# they cannot become canonical course-name tokens.
_KYPES_TAIL_RE = re.compile(
    r"(?:^|\s)(ΚΥΠΕΣ\s*[IVXΙ]+(?:\s*[,/]\s*[IVXΙ]+)*)\s*$", re.I)
_TTP_TAIL_RE = re.compile(r"(?:^|\s)(?:[ΕE]\s+)?(Τ\s*&\s*Τ[ΠP])\s*$", re.I)
_SESSION_RE = re.compile(r"(?:^|\s)([ΦΕE])(?:\s|$)")
# "ΟΜΑΔΑ 01/06", "ΟΜΑΔ Α ΤΟΜΚΟΣ", "ΟΜ.Β ΣΙΝΤΟΡΗΣ". The label belongs in its own
# field: left in the title it made five records out of one lab, one per
# subgroup, none of which matched the course they belong to.
_GROUP_RE = re.compile(
    # A group marker must be a TOKEN of its own.  Bare ``ΟΜ`` is deliberately
    # not accepted: it occurs inside ordinary course/lecturer words such as
    # ΔΕΔΟΜΕΝΩΝ, ΡΟΜΠΟΤΙΚΗ, ΤΟΜΚΟΣ and ΟΙΚΟΝΟΜΙΑ.  The previous permissive
    # expression stripped those internal letters and produced corrupted titles
    # such as "ΒΑΣΕΙΣ ΔΕΔ Ν" and "ΕΙΣΑΓΩΓΗ ΣΤΗ Ρ ΙΚΗ".
    r"(?<![Α-ΩA-Z0-9])(?:ΟΜΑΔΑ|ΟΜΑΔ|ΟΜ\.)\s*:?\s*"
    r"([Α-ΩA-Z0-9\-]{1,3}(?:\s*/\s*[Α-ΩA-Z0-9\-]{1,3})?)"
    r"(?![Α-ΩA-Z0-9])"
)
# Some editions put the group BEFORE the word ΟΜΑΔΑ: "Α’ ΟΜΑΔΑ
# ΔΕΝΑΖΗΣ (ΗΛ5)".  It is still session metadata, not part of the subject.
_LEADING_GROUP_RE = re.compile(
    r"^\s*([Α-ΩA-Z0-9]{1,3})[’'΄]?\s+ΟΜΑΔΑ\b\s*", re.I)

_INITIAL_RE = re.compile(r"^[Α-ΩA-Z]\.?$")
_ALLCAPS_RE = re.compile(r"^[Α-ΩΆΈΉΊΌΎΏΪΫA-Z\s./&Μ.\-]+$")


def score(probe) -> float:
    """
    How confident this parser is that the document is a weekly timetable (0.0 - 1.0), from its key phrases and tables.
    """
    if probe.document is None:
        return 0.0

    value = 0.0
    if probe.has_any("ΩΡΟΛΟΓΙΟ ΠΡΟΓΡΑΜΜΑ", "ΠΡΟΓΡΑΜΜΑ ΧΕΙΜΕΡΙΝΟΥ ΕΞΑΜΗΝΟΥ",
                     "ΠΡΟΓΡΑΜΜΑ ΕΑΡΙΝΟΥ ΕΞΑΜΗΝΟΥ"):
        value += 0.4

    # The decisive structural test, and the one that survives any retitling:
    # a header row naming three or more weekdays is a weekly matrix and
    # nothing else in this corpus is.
    matrix_tables = 0
    for table in probe.tables[:12]:
        rows = grids.table_grid(table)
        if _weekday_header(rows) is not None:
            matrix_tables += 1
    if matrix_tables >= 2:
        value += 0.5
    elif matrix_tables == 1:
        value += 0.3

    # An examiner column means it is the exam schedule, not this.
    if probe.tables_with_roles("date", "examiners"):
        value -= 0.4

    return value


def _weekday_in_cell(cell: str) -> str | None:
    """Weekday named anywhere in a header cell, not necessarily by itself."""
    folded = grids.strip_accents(grids.flatten(cell)).upper()
    for day in _WEEKDAYS:
        if re.search(rf"(?<![Α-ΩA-Z]){day}(?![Α-ΩA-Z])", folded):
            return day
    return None


def _weekday_header(rows: list[list[str]]) -> int | None:
    """
    Index of the row naming the weekdays, or None.

    Scans the WHOLE table. This used to look only at the first six rows, on
    the assumption that the banner above the header is short. It usually is --
    but "ΚΑΤΕΥΘΥΝΣΕΙΣ ΕΞΥΠΝΑ ΔΙΚΤΥΑ ΜΕ ΑΠΕ-ΥΨΗΛΕΣ ΤΑΣΕΙΣ - ΜΕΤΑΤΡΟΠΗ
    ΕΝΕΡΓΕΙΑΣ-..." is not, and if docling wraps a banner like that over several
    rows, or folds the page masthead into the same table, the header falls
    outside the window and the ENTIRE table is skipped in silence. A whole
    semester disappears and nothing says so.
    """
    for index, row in enumerate(rows):
        found = {_weekday_in_cell(cell) for cell in row}
        found.discard(None)
        if len(found) >= 3:
            return index
    return None


def _day_columns(header: list[str]) -> dict[int, str]:
    """
    Column index -> weekday, repairing an explicitly blank interior header.

    The spring 2025-26 4th-semester table physically has five weekday columns
    but its Tuesday header cell is empty.  The surrounding labels are Monday
    at column 1 and Wednesday at column 3.  When the COLUMN GAP and WEEKDAY
    GAP agree exactly, the missing label is deterministic and can be restored
    without guessing from body contents.
    """
    out: dict[int, str] = {}
    for index, cell in enumerate(header):
        day = _weekday_in_cell(cell)
        if day:
            out[index] = day

    ordered = {day: i for i, day in enumerate(_WEEKDAYS)}
    known = sorted(out.items())
    for (left_col, left_day), (right_col, right_day) in zip(known, known[1:]):
        col_gap = right_col - left_col
        day_gap = ordered[right_day] - ordered[left_day]
        if col_gap <= 1 or col_gap != day_gap:
            continue
        for step in range(1, col_gap):
            col = left_col + step
            if col not in out:
                out[col] = _WEEKDAYS[ordered[left_day] + step]
    return out


def _slot(value: str) -> tuple[str, str] | None:
    """
    Parse a time slot like '09:00-11:00' into (start, end); None if it is not a valid slot.
    """
    m = _SLOT_RE.match(grids.flatten(value))
    if not m:
        return None
    sh, sm, eh, em = m.groups()
    if not (0 <= int(sh) <= 23 and 0 <= int(eh) <= 23):
        return None
    return f"{int(sh):02d}:{int(sm or 0):02d}", f"{int(eh):02d}:{int(em or 0):02d}"


_ROOM_GROUP_RE = re.compile(r"\([^)]{1,40}\)")
_LETTERS_RE = re.compile(r"[Α-ΩA-Zα-ωa-z]")


def _segments(cell: str) -> list[str]:
    """
    Split a physical matrix cell only at source-visible boundaries.

    Two important rules:
      * preserve NEWLINES.  Flattening before the split destroyed the
        lecturer/title boundary of the first subject in a merged cell;
      * a room/venue line closes one subject when more text follows.  This
        includes parenthesised rooms, KΥΠΕΣ and the T&Τπ location marker.

    A special case handles one subject printed once followed by parallel group
    lecturer lines ("Α’ ΟΜΑΔΑ ...", "Β’ ΟΜΑΔΑ ..."): each group becomes a
    session of the SAME subject, not a new subject named after the lecturer.
    """
    raw_lines = [line.strip() for line in str(cell or "").split("\n")
                 if line.strip()]
    if not raw_lines:
        return []

    # Subject header + two or more group-specific lecturer/room lines.
    if len(raw_lines) >= 3 and not _LEADING_GROUP_RE.match(raw_lines[0]):
        grouped = raw_lines[1:]
        if len(grouped) >= 2 and all(_LEADING_GROUP_RE.match(line) for line in grouped):
            return [raw_lines[0] + "\n" + line for line in grouped]

    def closes(line: str) -> bool:
        """
        True if a line ends a timetable entry (it ends with a room or a known tail marker).
        """
        if _ROOM_TAIL_RE.search(line):
            return True
        return bool(_KYPES_TAIL_RE.search(line) or _TTP_TAIL_RE.search(line))

    # Line-preserving split.  This catches the spring cells where a T&Τπ or
    # KΥΠΕΣ venue sits between two subjects.
    pieces: list[str] = []
    current: list[str] = []
    for pos, line in enumerate(raw_lines):
        current.append(line)
        if closes(line) and any(x.strip() for x in raw_lines[pos + 1:]):
            pieces.append("\n".join(current))
            current = []
    if current:
        pieces.append("\n".join(current))
    if len(pieces) > 1:
        return pieces

    # Same-line fallback: a parenthesised room can be followed immediately by
    # another title with no newline.  Split on the RAW string so any existing
    # line breaks before the room remain available to _claim().
    raw = str(cell or "")
    groups = list(_ROOM_GROUP_RE.finditer(raw))
    if not groups:
        return [cell]
    if not any(raw[g.end():].strip() for g in groups):
        return [cell]

    out: list[str] = []
    cursor = 0
    for group in groups:
        chunk = raw[cursor:group.end()].strip()
        if chunk:
            out.append(chunk)
        cursor = group.end()
    tail = raw[cursor:].strip()
    if tail:
        out.append(tail)

    cleaned: list[str] = []
    for piece in out:
        if len(_LETTERS_RE.findall(piece)) < 3 and cleaned:
            cleaned[-1] = f"{cleaned[-1]} {piece}".strip()
        else:
            cleaned.append(piece)
    return cleaned or [cell]


def _strip_unbracketed_venue(line: str) -> tuple[str, str]:
    """Remove a trailing unparenthesised venue and return (text, room)."""
    for pattern in (_KYPES_TAIL_RE, _TTP_TAIL_RE):
        m = pattern.search(line)
        if m:
            room = grids.flatten(m.group(1))
            return grids.flatten(line[:m.start()]), room
    return line, ""


def _split_cell(cell: str) -> dict:
    """
    Pull what is unambiguous out of one timetable cell.

    Returns the room, the session type, the subgroup label and the remaining
    LINES. Which line is the lecturer is decided later, in `parse`, because
    that decision needs evidence from the whole document -- see `_claim`.
    """
    out: dict = {}
    lines = [l.strip() for l in cell.split("\n") if l.strip()]
    if not lines:
        return out

    session = None
    cleaned: list[str] = []
    for line in lines:
        m = _ROOM_TAIL_RE.search(line)
        if m:
            out.setdefault("room", grids.flatten(m.group(1)))
            line = line[:m.start()].strip()
        else:
            line, room = _strip_unbracketed_venue(line)
            if room:
                out.setdefault("room", room)
        s = _SESSION_RE.search(" " + line + " ")
        if s:
            session = {"Φ": "φροντιστήριο"}.get(s.group(1), "εργαστήριο")
            line = _SESSION_RE.sub(" ", " " + line + " ").strip()
        folded_line = grids.strip_accents(line).upper()
        leading = _LEADING_GROUP_RE.match(folded_line)
        if leading:
            out.setdefault("group", leading.group(1).replace(" ", ""))
            # Keep the lecturer/remaining text, drop only "Α’ ΟΜΑΔΑ".
            line = _LEADING_GROUP_RE.sub("", line).strip()
            folded_line = grids.strip_accents(line).upper()
        g = _GROUP_RE.search(folded_line)
        if g:
            out.setdefault("group", g.group(1).replace(" ", ""))
            line = _GROUP_RE.sub(" ", grids.strip_accents(line).upper()).strip()
        if line:
            cleaned.append(grids.flatten(line))

    if session:
        out["session_type"] = session
    out["lines"] = cleaned
    return out


def _mid_words(lines: list[str]) -> set[str]:
    """
    Words printed somewhere other than at the end of a line.

    A lecturer's name is always last. The second line of a wrapped title is
    not, and it looks exactly like a surname when it stands alone: "ΨΗΦΙΑΚΗ
    ΕΠΕΞΕΡΓΑΣΙΑ / ΣΗΜΑΤΩΝ Ε" taught the parser that ΣΗΜΑΤΩΝ was a person, and
    every cell of that course then lost the word from its title. A token
    followed by an initial or by a slash-joined run is not counted as a
    middle, or "ΜΠΙΡΜΠΑΣ Α./ΜΠΙΡΜΠΑΣ Μ." would disqualify ΜΠΙΡΜΠΑΣ.
    """
    out: set[str] = set()
    tokens = " ".join(lines).split()
    for index in range(len(tokens) - 1):
        following = tokens[index + 1]
        # Not a middle if what follows is an initial, a slash-joined run, or
        # a bracket: "ΔΕΝΑΖΗΣ (Αίθουσα Η/ΥΤ&ΤΠ)" has an opening bracket the
        # room regex could not close, and counting ΔΕΝΑΖΗΣ as a middle
        # disqualified a real lecturer everywhere else in the document.
        if _INITIAL_RE.match(following) or "/" in following \
                or following.startswith("(") or tokens[index].endswith("/"):
            continue
        out.add(grids.strip_accents(tokens[index]).upper())
    return out


def _claim(lines: list[str], banned: set[str]) -> tuple[str, list[str]]:
    """
    (course, lecturers) for one cell's lines.

    Lecturer blocks can occupy MORE THAN ONE trailing line.  Spring 2025-26
    contains, for example, a course title followed by
    "ΜΙΧΑΛΑΚΑΚΟΥ/ΚΟΥΤΜΟΣ" and then
    "ΝΙΚΟΛΑΙΔΗΣ/ΡΩΜΑΙΟΣ/ΣΟΥΦΛΑΣ".  Peeling only the final line left the
    first lecturer line inside the subject name.

    We peel trailing lines only while each line satisfies the same conservative
    surname-run test used previously.  Wrapped title words that the document
    also prints mid-title remain protected by `banned`.
    """
    if not lines:
        return "", []

    from funcs.table_fields import _split_examiners

    remaining = list(lines)
    claimed_rev: list[list[str]] = []
    while len(remaining) > 1:
        tail = remaining[-1]
        unambiguous = bool(tail) and _ALLCAPS_RE.match(tail) and (
            "/" in tail or (len(tail.split()) == 1 and len(tail) >= 5)
        )
        if not unambiguous:
            break
        parts = [p for p in tail.split("/") if p.strip()]
        if any(grids.strip_accents(p.split()[0]).upper() in banned
               for p in parts if p.split()):
            break
        people = _split_examiners(tail)
        if not people:
            break
        claimed_rev.append(people)
        remaining.pop()

    people: list[str] = []
    for group in reversed(claimed_rev):
        for person in group:
            if person not in people:
                people.append(person)
    return " ".join(remaining), people


def _course_key(course: str) -> str:
    """
    What makes two cells the same course.

    Accent- and case-insensitive, punctuation and spacing removed, because the
    same course is printed "ΤΕΧΝΙΚΗ ΜΗΧΑΝΙΚΗ" in one cell and "ΤΕΧΝΙΚΗ
    ΜΗΧΑΝΙΚΗ Φ" in the next -- the session marker has already been stripped by
    _split_cell, but the spacing has not.
    """
    from funcs.identifiers import GREEK_TO_LATIN

    folded = grids.strip_accents(course).upper().translate(GREEK_TO_LATIN)
    return re.sub(r"[^Α-ΩA-Z0-9]", "", folded)



def _subject_tokens(course: str) -> list[str]:
    """Stable word tokens used only to decide whether two titles are aliases."""
    from funcs.identifiers import GREEK_TO_LATIN

    folded = grids.strip_accents(course).upper().translate(GREEK_TO_LATIN)
    return re.findall(r"[A-Z0-9]+", folded)


def _one_edit_apart(left: str, right: str) -> bool:
    """True for a single insertion/deletion/substitution in long OCR tokens."""
    if left == right:
        return True
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) > len(right):
        left, right = right, left
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    # right is exactly one character longer
    i = j = misses = 0
    while i < len(left) and j < len(right):
        if left[i] == right[j]:
            i += 1; j += 1
        else:
            misses += 1; j += 1
            if misses > 1:
                return False
    return True


def _token_alias(left: str, right: str) -> bool:
    """
    Whether two title tokens can be the same printed word.

    Exact words always match.  A token of at least three characters may also
    be an abbreviation of the other ("ΣΥΣΤ." -> "ΣΥΣΤΗΜΑΤΑ", "ΟΛΟΚΛ" ->
    "ΟΛΟΚΛΗΡΩΜΕΝΩΝ").  One- and two-character tokens are kept exact so roman
    numerals and short words cannot create broad fuzzy matches.
    """
    if left == right:
        return True
    if min(len(left), len(right)) < 3:
        return False
    if left.startswith(right) or right.startswith(left):
        return True
    # Long Greek OCR/text-layer words occasionally lose one character
    # (ΗΛΕΚΤΡΑΚΟΥΣΤΙΚΗ vs ΗΛΕΚΤΡΟΑΚΟΥΣΤΙΚΗ).  A one-edit allowance is narrow
    # enough to repair that without turning subject matching into fuzzy search.
    return min(len(left), len(right)) >= 8 and _one_edit_apart(left, right)


def _subject_match(left: str, right: str) -> tuple[int, int, int] | None:
    """
    Conservative evidence that two parsed titles name the same subject.

    Returns a sortable score, or None.  This deliberately is not edit-distance
    fuzzy matching: two real course names in the same track may share many
    words.  We only accept ordered, token-prefix relations that are exactly
    what the timetable uses for abbreviated lab labels.

    Score fields are (strength, matched tokens, -extra tokens).
    """
    a, b = _subject_tokens(left), _subject_tokens(right)
    if not a or not b:
        return None
    if a == b:
        return (4, len(a), 0)

    # Same number of words, some abbreviated in one spelling.
    if len(a) == len(b) and all(_token_alias(x, y) for x, y in zip(a, b)):
        if any(x != y for x, y in zip(a, b)):
            return (3, len(a), 0)

    # One title is the beginning of the other.  This covers lab labels such as
    # "ΠΡΟΗΓΜΕΝΑ ΜΙΚΡΟΥΠΟΛΟΓΙΣΤΙΚΑ" vs
    # "ΠΡΟΗΓΜΕΝΑ ΜΙΚΡΟΥΠΟΛΟΓΙΣΤΙΚΑ ΣΥΣΤΗΜΑΤΑ".  Two words are normally
    # required.  A single long word is accepted only for a non-lecture variant
    # by _resolve_subject_aliases below.
    short, long = (a, b) if len(a) < len(b) else (b, a)
    if all(_token_alias(x, y) for x, y in zip(short, long)):
        if len(short) >= 2:
            return (2, len(short), -(len(long) - len(short)))
        if len(short[0]) >= 8:
            return (1, 1, -(len(long) - 1))
    return None


def _strip_group_from_course(course: str) -> tuple[str, str]:
    """Remove a subgroup label even when PDF extraction glued it to the title."""
    folded = grids.strip_accents(course).upper()
    match = _GROUP_RE.search(folded)
    if not match:
        return grids.flatten(course), ""
    group = match.group(1).replace(" ", "")
    # Positions are stable here: strip_accents/case conversion do not change
    # string length for the Greek/ASCII text used in these labels.
    cleaned = (course[:match.start()] + " " + course[match.end():]).strip()
    return grids.flatten(cleaned), group


def _resolve_subject_aliases(cells: list[dict]) -> dict[str, tuple[str, str]]:
    """
    parsed-title key -> (canonical key, canonical display title).

    Subject *identity* may use an abbreviated lab/tutorial spelling, but the
    DISPLAY TITLE must come from a trustworthy full subject spelling actually
    printed in the timetable.  The previous implementation let aliases vote
    for one another transitively.  That could choose a short/mangled spelling
    as the canonical title even when a clean lecture title existed.

    The rule here is intentionally asymmetric:

      1. ordinary lecture/theory cells are anchors;
      2. lab/tutorial/group variants may attach to one uniquely matching
         anchor using the conservative token-prefix matcher above;
      3. an anchor is never renamed by a non-anchor;
      4. if no unique anchor exists, the exact printed title is kept.

    This gives "one record per subject" without synthesising a new title and
    without letting a laboratory abbreviation become the subject name.
    """
    stats: dict[str, dict] = {}
    for cell in cells:
        title = grids.flatten(cell.get("course", ""))
        if not title:
            continue
        key = _course_key(title)
        if not key:
            continue
        item = stats.setdefault(key, {
            "titles": [], "count": 0, "lectures": 0, "nonlectures": 0,
            "grouped": 0,
        })
        if title not in item["titles"]:
            item["titles"].append(title)
        item["count"] += 1
        if cell.get("session_type", "διάλεξη") == "διάλεξη":
            item["lectures"] += 1
        else:
            item["nonlectures"] += 1
        if cell.get("group"):
            item["grouped"] += 1

    if not stats:
        return {}

    # Exact-key display title.  We never construct a title from tokens; the
    # chosen value is always a spelling that appeared in the source.
    display = {
        key: max(item["titles"], key=lambda t: (len(_subject_tokens(t)), len(t)))
        for key, item in stats.items()
    }

    # Strong anchors are titles seen as ordinary lectures.  A title that only
    # appears in a lab/tutorial must not rename a lecture subject.
    anchors = [key for key, item in stats.items() if item["lectures"] > 0]
    aliases: dict[str, tuple[str, str]] = {
        key: (key, display[key]) for key in stats
    }

    for key, item in stats.items():
        # A clean lecture spelling is already the preferred subject name.  It
        # can still be an abbreviated lecture in theory, but renaming anchors
        # is where the old transitive alias logic made display names unstable.
        if key in anchors:
            continue

        title = display[key]
        candidates: list[tuple[tuple[int, int, int], str]] = []
        for anchor in anchors:
            match = _subject_match(title, display[anchor])
            if match is None:
                continue
            candidates.append((match, anchor))

        if not candidates:
            continue

        candidates.sort(reverse=True)
        best_match, best = candidates[0]
        # Two equally good anchors means the abbreviation is ambiguous.  Keep
        # it separate rather than inventing a subject assignment.
        if len(candidates) > 1 and candidates[1][0] == best_match:
            continue

        aliases[key] = (best, display[best])

    return aliases


def _strip_known_teachers(course: str, known: set[str]) -> tuple[str, list[str]]:
    """
    Remove a trailing lecturer name the cell ran into the course title.

    `_split_cell` can only claim a lecturer when the cell has a last LINE to
    look at. Where the same course is printed on one line -- "ΗΛΕΚΤΡΙΚΑ
    ΚΥΚΛΩΜΑΤΑ Ι ΜΠΕΧΛΙΟΥΛΗΣ (ΒΑ)" -- it cannot, and the name stays in the
    title. The course then looks like a different course from the cell that
    happened to wrap, and one course became three records.

    Guessing is still not allowed. A trailing token is removed only when the
    SAME document already claimed it as a lecturer somewhere a line break made
    it unambiguous. The evidence comes from the timetable itself, never from a
    pattern that merely looks like a surname.
    """
    if not known:
        return course, []

    # "ΜΠΙΡΜΠΑΣ Α." and "ΜΠΙΡΜΠΑΣ Μ." are two claimed names and one surname.
    # Matching only the full string left "ΔΕΝΑΖΗΣ/ΜΠΙΡΜΠΑΣ Μ." in the title
    # and made a second copy of a course that already existed.
    known = set(known) | {name.split()[0] for name in known if name.split()}

    tokens = course.split()
    found: list[str] = []
    while tokens:
        # "ΔΕΝΑΖΗΣ/ΜΠΙΡΜΠΑΣ Μ." arrives as two tokens and the initial is not a
        # name, so the run stopped dead on it and the whole thing stayed in
        # the title.
        if len(tokens) > 1 and _INITIAL_RE.match(tokens[-1]):
            head = grids.strip_accents(tokens[-2]).upper().strip("/.,")
            if head and all(any(grids.strip_accents(k).upper() == n
                                for k in known)
                            for n in head.split("/") if n):
                initial = tokens.pop()
                names = [n for n in head.split("/") if n]
                names[-1] = f"{names[-1]} {initial}"
                found[:0] = names
                tokens.pop()
                continue
        tail = grids.strip_accents(tokens[-1]).upper().strip("/.,")
        names = [n for n in tail.split("/") if n]
        if names and all(
                any(grids.strip_accents(k).upper() == n for k in known)
                for n in names):
            found[:0] = names
            tokens.pop()
            continue
        break

    # An empty result means the cell held nothing but names. That is not a
    # course and the caller must not treat it as one -- it is the tail of the
    # cell above, which docling split across two rows.
    return " ".join(tokens), found


def _strip_room_tail(course: str, rooms: set[str]) -> str:
    """
    Remove a room the source printed without its opening bracket.

    One cell of the ninth semester reads "ΠΡΟΣΑΡΜΟΣΤΙΚΟΣ ΕΛΕΓΧΟΣ & ΕΝΙΣΧΥΤΙΚΗ
    ΜΑΘΗΣΗ E Εργ.Υπολ.Ελέγχου)" -- the bracket never opens, `_ROOM_TAIL_RE`
    cannot match, and the course split in two. Only rooms this document names
    properly somewhere else are removed.
    """
    if not rooms:
        return course
    words = course.split()
    while len(words) > 1:
        for size in (3, 2, 1):
            if len(words) <= size:
                continue
            tail = _course_key(" ".join(words[-size:]))
            if tail and tail in rooms:
                words = words[:-size]
                break
        else:
            break
    return " ".join(words)


def _merge_spans(entries: list[dict]) -> list[dict]:
    """
    Collapse consecutive hours of the same session into one span.

    Two cells merge when they are the same day, the same room, the same kind
    of session, and the second starts exactly when the first ends. Anything
    else stays separate: a course taught 9-11 and again 15-17 on one day is
    two spans and should read as two.
    """
    entries.sort(key=lambda e: (_DAY_ORDER.get(e["day"], 99), e["start"]))
    out: list[dict] = []
    for entry in entries:
        previous = out[-1] if out else None
        if (previous
                and previous["day"] == entry["day"]
                and previous["room"] == entry["room"]
                and previous["session_type"] == entry["session_type"]
                and previous.get("group", "") == entry.get("group", "")
                and previous["end"] == entry["start"]):
            previous["end"] = entry["end"]
            continue
        out.append(dict(entry))
    return out


def _render_course(course: str, spans: list[dict], meta: dict,
                   printed: list[str]) -> str:
    """Greek text summary of one course: semester, track and every weekly session."""
    bits = [f"{course}."]

    if meta.get("semester"):
        bits.append(f"Εξάμηνο: {meta['semester']}ο.")
    if meta.get("track"):
        bits.append(f"Κατεύθυνση: {meta['track']}.")
    if meta.get("group"):
        bits.append(f"Ομάδα: {meta['group']}.")
    if meta.get("teachers"):
        bits.append("Διδάσκων: " + ", ".join(meta["teachers"]) + ".")

    lines = []
    for span in spans:
        detail = []
        if span["session_type"] != "διάλεξη":
            detail.append(span["session_type"])
        if span["room"]:
            detail.append(f"αίθουσα {span['room']}")
        if span.get("group"):
            detail.append(f"ομάδα {span['group']}")
        suffix = f" ({', '.join(detail)})" if detail else ""
        day = _DAY_LABEL.get(span["day"], span["day"].title())
        lines.append(f"{day} {span['start']}-{span['end']}{suffix}")
    bits.append("Ωρολόγιο πρόγραμμα: " + "· ".join(lines) + ".")

    total = sum(_hours(span) for span in spans)
    if total:
        bits.append(f"Σύνολο ωρών εβδομαδιαίως: {total}.")

    # The cells as printed, once each. If the course/lecturer split was wrong
    # in any of them, the original text is still in front of the model.
    if printed:
        bits.append("Όπως τυπώνεται στο πρόγραμμα: "
                    + "; ".join(f"«{p}»" for p in printed) + ".")
    return " ".join(bits)


def _hours(span: dict) -> int:
    """Length of a session in whole hours (0 if the times cannot be read)."""
    try:
        return int(span["end"][:2]) - int(span["start"][:2])
    except (ValueError, TypeError):
        return 0


def _looks_like_schedule(rows: list[list[str]]) -> bool:
    """Enough matrix evidence to preserve a table even if its header broke."""
    weekdays = {
        day for row in rows for cell in row
        if (day := _weekday_in_cell(cell)) is not None
    }
    slots = sum(1 for row in rows for cell in row if _slot(cell))
    return len(weekdays) >= 3 or slots >= 2


def _native_schedule_grid(
    path: Path,
    page: int | None,
    used: dict[int, set[int]],
) -> list[list[str]] | None:
    """
    A complete, internally consistent PDF table matrix for this Docling table.

    Docling and pdfplumber may choose different column boundaries.  The old
    implementation took Docling's column indices and then repaired individual
    cell contents with pdfplumber.  On this document that moved the leading
    time cell to the final column, assigned courses to the wrong weekdays and
    turned lecturer-only fragments into courses.

    For PDFs we instead take header, times and course cells from ONE complete
    pdfplumber matrix.  Docling still supplies routing, page provenance and the
    captions above the table.  If no native matrix matches, the caller falls
    back to the complete Docling grid; the two coordinate systems are never
    mixed.
    """
    if page is None:
        return None
    already = used.setdefault(page, set())
    for index, matrix in enumerate(line_repair.table_grids_for(path, page)):
        if index in already or _weekday_header(matrix) is None:
            continue
        already.add(index)
        return matrix
    return None


def parse(path: str | Path) -> Iterator[Record]:
    """
    Every table is READ before any of it is grouped.

    Two of the rules below need evidence from the whole document rather than
    from one table:

      * whether a word is a lecturer. ΦΕΙΔΑΣ stands alone on the seventh
        semester's page and is run into the title on the third's; read a table
        at a time, the third semester never learns it and "ΑΝΤΙΚΕΙΜΕΝΟΣΤΡΕΦΗΣ
        ΤΕΧΝΟΛΟΓΙΑ ΦΕΙΔΑΣ" stays a course whose name ends in a person.

      * whether a cell holds two courses. "ΥΨΗΛΕΣ ΤΑΣΕΙΣ ΗΛΕΚΤΡΟΝΙΚΑ ΙΣΧΥΟΣ Ι"
        is two labs printed in one cell with no bracket between them, and the
        only way to know that is that both halves are courses this document
        names elsewhere.

    So: pass 1 reads the cells, pass 2 decides names and titles from what all
    of them say together, pass 3 groups and emits.
    """
    from funcs import table_fields

    path = Path(path)
    document = loader.load(path)
    seen = 0
    records: list[Record] = []
    failures: list[str] = []
    native_used: dict[int, set[int]] = {}
    above = grids.captions_for_tables(document)
    blocks: list[dict] = []

    # ---- pass 1: read every cell of every table -----------------------------
    for table in getattr(document, "tables", []) or []:
        page = grids.table_page(table)
        docling_rows = grids.table_grid(table)
        native_rows = _native_schedule_grid(path, page, native_used)
        rows = native_rows or docling_rows
        source = "pdfplumber" if native_rows is not None else "docling"
        if not rows:
            failures.append(f"page {page}: empty table")
            continue
        captions = above.get(getattr(table, "self_ref", None), [])
        header_index = _weekday_header(rows)
        if header_index is None:
            # Loud, not silent. A skipped table is a whole semester missing
            # from the index, and the only symptom otherwise is that the
            # assistant does not know those courses exist. The first row is
            # logged so the reason is diagnosable without a debugger.
            log.warning(
                "timetable: no weekday header in the %d-row table on page %s; "
                "skipping it. First row: %.120s",
                len(rows), page, " | ".join(rows[0]))
            if _looks_like_schedule(rows):
                failures.append(f"page {page}: no weekday header")
            continue

        days = _day_columns(rows[header_index])
        captions = grids.captions_above(rows, header_index) + captions
        # A native matrix already contains pdfplumber's line breaks.  Running
        # the old per-cell repair over it would mix two table detections again.
        lookup = ({} if native_rows is not None
                  else line_repair.lookup_for(path, page))

        banner = table_fields.canonical_fields({}, captions=captions)

        cells: list[dict] = []
        for row in rows[header_index + 1:]:
            # Line breaks restored before the cell is read: without them every
            # cell is one line, the "last line is the lecturer" rule can never
            # fire, and the lecturer stays glued to the course title -- which
            # made the same course look like two different ones depending on
            # whether its cell happened to name a lecturer.
            row = line_repair.restore(row, lookup) if lookup else list(row)

            slot = None
            # Search every column before the first weekday. Some Docling
            # layouts insert a masthead fragment before Ώρα, so row[:2] can
            # miss the actual time column.
            first_day = min(days) if days else min(2, len(row))
            for cell in row[:max(1, first_day)]:
                slot = _slot(cell)
                if slot:
                    break
            if not slot:
                continue
            start, end = slot

            for index, day in days.items():
                if index >= len(row):
                    continue
                cell = row[index]
                if not cell.strip():
                    continue
                # An hour label that leaked into a day column. docling
                # sometimes shifts the leading Ώρα column into the grid, and
                # "10-11" was being indexed as a course taught on Friday.
                if _slot(cell):
                    continue
                for segment in _segments(cell):
                    parsed = _split_cell(segment)
                    if not parsed.get("lines"):
                        continue
                    parsed.update({"day": day, "start": start, "end": end,
                                   "column": index,
                                   "printed": grids.flatten(segment)})
                    cells.append(parsed)

        blocks.append({
            "page": page, "rows": rows, "source": source, "days": days,
            "header_index": header_index, "cells": cells,
            "semester": banner.get("semester"), "track": banner.get("track"),
            "group": banner.get("course_group"),
            "period": next((p for p in (_period(c) for c in captions) if p),
                           None),
        })

    # ---- pass 2: decide names and titles from the whole document ------------
    middles: set[str] = set()
    for block in blocks:
        for parsed in block["cells"]:
            middles |= _mid_words(parsed["lines"])

    known: set[str] = set()
    for block in blocks:
        for parsed in block["cells"]:
            course, people = _claim(parsed["lines"], middles)
            parsed["course"], parsed["teachers"] = course, people
            known.update(people)

    rooms = {_course_key(parsed["room"]) for block in blocks
             for parsed in block["cells"] if parsed.get("room")}
    for block in blocks:
        for parsed in block["cells"]:
            course, extra = _strip_known_teachers(
                _strip_room_tail(parsed["course"], rooms), known)
            course, embedded_group = _strip_group_from_course(course)
            parsed["course"] = course
            if embedded_group and not parsed.get("group"):
                parsed["group"] = embedded_group
            parsed["teachers"] = list(parsed["teachers"]) + [
                name for name in extra if name not in parsed["teachers"]]

    # Keep the best source spelling for every title key.  Besides the exact
    # word-boundary split, _split_on_titles can now recover two subjects that
    # pdfplumber placed in one cell with an unparenthesised venue between them
    # (common in the 2025-26 spring timetable).
    title_map: dict[str, str] = {}
    for block in blocks:
        for parsed in block["cells"]:
            title = grids.flatten(parsed.get("course", ""))
            key = _course_key(title)
            if key and (key not in title_map or len(title) > len(title_map[key])):
                title_map[key] = title
    for block in blocks:
        block["cells"] = [piece for parsed in block["cells"]
                          for piece in _split_on_titles(parsed, title_map)]

    # ---- pass 3: resolve subject aliases, then group ------------------------
    # A subject may be printed in full for theory and abbreviated for a lab or
    # tutorial.  Resolve those spellings BEFORE dictionary grouping so the
    # session type/group affects the span, never the identity of the record.
    for block in blocks:
        block["subject_aliases"] = _resolve_subject_aliases(block["cells"])

    for block in blocks:
        page, semester = block["page"], block["semester"]
        track, group, period = block["track"], block["group"], block["period"]
        courses: dict[str, dict] = {}
        # The course each day column was last talking about, so a cell holding
        # only a lecturer can be attached to it.
        last_in_column: dict[int, str] = {}

        for parsed in block["cells"]:
            canonical_title = ""
            course = parsed["course"]
            if not course.strip():
                # The cell was nothing but lecturer names -- the tail of the
                # cell above, which docling split across two rows, or the
                # second subgroup of a lab: "ΟΜΑΔΑ Β ΚΑΛΕΡΗΣ". It was
                # arriving as a course called "ΜΟΥΡΤΖΟΠΟΥΛΟΣ/ΧΑΤΖΗΑΝΤΩΝΙΟΥ".
                # Its hour is real and belongs to whatever that column was
                # last teaching.
                previous = last_in_column.get(parsed["column"])
                if previous is None:
                    continue
                key = previous
            else:
                raw_key = _course_key(course)
                key, canonical_title = block["subject_aliases"].get(
                    raw_key, (raw_key, course))
                last_in_column[parsed["column"]] = key

            if key in courses:
                bucket = courses[key]
                # Canonical subject resolution chooses the richest safe title;
                # never let a short lab abbreviation replace it afterwards.
                if course.strip() and not bucket.get("title"):
                    bucket["title"] = canonical_title or course
            else:
                title = (canonical_title if course.strip() else course)
                bucket = courses.setdefault(key, {
                    "title": title, "entries": [], "teachers": [],
                    "printed": [], "page": page,
                })
            # Teachers, printed variants and sessions are accumulated across
            # theory/lab/tutorial spellings of the same subject.
            for person in parsed["teachers"]:
                if person not in bucket["teachers"]:
                    bucket["teachers"].append(person)
            if parsed["printed"] not in bucket["printed"]:
                bucket["printed"].append(parsed["printed"])
            bucket["entries"].append({
                "day": parsed["day"], "start": parsed["start"],
                "end": parsed["end"], "room": parsed.get("room", ""),
                "session_type": parsed.get("session_type", "διάλεξη"),
                "group": parsed.get("group", ""),
            })

        log.info("timetable page %s (%s): %d rows, header at %d, "
                 "%d day column(s), semester=%s track=%s -> %d course(s)",
                 page, block["source"], len(block["rows"]),
                 block["header_index"], len(block["days"]),
                 semester, (track or "-")[:30], len(courses))

        if not courses and _looks_like_schedule(block["rows"]):
            failures.append(f"page {page}: structured parse produced no courses")
            continue

        for bucket in courses.values():
            spans = _merge_spans(bucket["entries"])
            title = bucket["title"]

            metadata: dict = {
                "kind": "timetable_course",
                "course": title,
                "course_title": title,
                "teachers": bucket["teachers"],
                "day": [span["day"] for span in spans],
                "time": [f"{span['start']}-{span['end']}" for span in spans],
                "room": [span["room"] for span in spans if span["room"]],
                "session_type": sorted({span["session_type"] for span in spans}),
                "sessions": len(spans),
                "weekly_hours": sum(_hours(span) for span in spans),
            }
            groups = [span["group"] for span in spans if span.get("group")]
            if semester is not None:
                metadata["semester"] = semester
            if track:
                metadata["track"] = track
            if group:
                metadata["group"] = group
            elif groups:
                metadata["group"] = sorted(dict.fromkeys(groups))
            if period:
                metadata["period"] = period

            records.append(Record(
                kind="timetable_course",
                text=_render_course(title, spans, metadata, bucket["printed"]),
                metadata=metadata,
                page=bucket["page"],
            ))
            seen += 1

    # Atomic failure: do not yield a mixture of good structured records and
    # giant pseudo-records.  Ingestion catches this and invokes its genuine
    # emergency chunker.  Direct parser callers get a clear exception instead
    # of silently indexing corrupt weekday/course metadata.
    if failures:
        raise RuntimeError("weekly timetable parse incomplete: "
                           + "; ".join(failures))
    if not records:
        raise RuntimeError("weekly timetable parser produced no course records")

    log.info("%s: %d timetable course record(s)", path.name, seen)
    yield from records


def _split_on_titles(parsed: dict, titles: dict[str, str]) -> list[dict]:
    """
    Split one extracted cell when it demonstrably contains multiple subjects.

    Older code only tried every whitespace cut and therefore failed when a
    venue sat between the titles, e.g.

        ΣΥΣΤΗΜΑΤΑ ΑΥΤΟΜΑΤΟΥ ΕΛΕΓΧΟΥ Ε ΚΥΠΕΣ III ΗΛΕΚΤΡΙΚΕΣ ΜΗΧΑΝΕΣ Ε

    After session extraction the KΥΠΕΣ text remains between the two known
    course names, so no whitespace cut yields two exact keys.  We now use the
    document's own independently observed course-title keys as anchors.  Two
    or more non-overlapping anchors must occur in the combined key; otherwise
    nothing is split.  The emitted display title is an actual spelling seen
    elsewhere in this same timetable, never a synthesized guess.
    """
    course = grids.flatten(parsed.get("course", ""))
    whole = _course_key(course)
    if not whole:
        return [parsed]

    # Preserve the simple exact-word split first; it is maximally transparent.
    words = course.split()
    for cut in range(1, len(words)):
        head, tail = " ".join(words[:cut]), " ".join(words[cut:])
        hk, tk = _course_key(head), _course_key(tail)
        if hk in titles and tk in titles:
            first, second = dict(parsed), dict(parsed)
            first["course"], second["course"] = titles[hk], titles[tk]
            return [first, second]

    # Find proper title-key substrings.  Prefer longer anchors so a short title
    # nested inside a longer independently named subject does not win.
    hits: list[tuple[int, int, str]] = []
    for key, title in titles.items():
        if not key or key == whole or len(key) < 8:
            continue
        pos = whole.find(key)
        while pos >= 0:
            hits.append((pos, pos + len(key), key))
            pos = whole.find(key, pos + 1)
    if len(hits) < 2:
        return [parsed]

    selected: list[tuple[int, int, str]] = []
    for hit in sorted(hits, key=lambda h: (-(h[1] - h[0]), h[0])):
        if any(not (hit[1] <= x[0] or hit[0] >= x[1]) for x in selected):
            continue
        selected.append(hit)
    selected.sort()
    if len(selected) < 2:
        return [parsed]

    # Be conservative: the known subject anchors must explain most of the
    # combined key.  The uncovered part may be venue/session debris, but not a
    # third unknown academic title.
    covered = sum(end - start for start, end, _ in selected)
    if covered / max(1, len(whole)) < 0.68:
        return [parsed]

    out: list[dict] = []
    for _start, _end, key in selected:
        piece = dict(parsed)
        piece["course"] = titles[key]
        out.append(piece)
    return out


def _period(caption: str) -> str | None:
    """Teaching period in a caption: 'χειμερινό' (winter), 'εαρινό' (spring) or None."""
    folded = grids.strip_accents(caption).upper()
    if "ΧΕΙΜΕΡΙΝ" in folded:
        return "χειμερινό"
    if "ΕΑΡΙΝ" in folded:
        return "εαρινό"
    return None


def _render(day: str, start: str, end: str, parsed: dict,
            metadata: dict, raw: str) -> str:
    """Greek text of one timetable slot: day, time, course, session type, room and more."""
    label = _DAY_LABEL.get(day, day.title())
    bits = [f"{label} {start}-{end}: {parsed.get('course', '')}."]
    if parsed.get("session_type") and parsed["session_type"] != "διάλεξη":
        bits.append(f"Τύπος: {parsed['session_type']}.")
    if parsed.get("room"):
        bits.append(f"Αίθουσα: {parsed['room']}.")
    if parsed.get("teachers"):
        bits.append("Διδάσκων: " + ", ".join(parsed["teachers"]) + ".")
    if metadata.get("semester"):
        bits.append(f"Εξάμηνο: {metadata['semester']}ο.")
    if metadata.get("track"):
        bits.append(f"Κατεύθυνση: {metadata['track']}.")
    if metadata.get("group"):
        bits.append(f"Ομάδα: {metadata['group']}.")
    # The cell as printed, always. If the split above got the course/lecturer
    # boundary wrong, the correct text is still in front of the model.
    bits.append(f"Όπως τυπώνεται στο πρόγραμμα: «{grids.flatten(raw)}».")
    return " ".join(b for b in bits if b)