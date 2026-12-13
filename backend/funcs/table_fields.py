"""
Canonical fields for record-style table rows.

The chunker promotes every table column to metadata under its printed header,
which is what makes `where={"ΜΑΘΗΜΑ": ...}` work without any mapping. The
problem is that the header is whatever the document happened to print: the
exam schedule uses ΗΜΕΡ/ΝΙΑ on one page and ΗΜΕΡΟΜΗΝΙΑ on the next, so a
filter on either one silently misses half the corpus.

This module adds a second, stable set of keys alongside the raw ones. Nothing
is removed -- the Greek headers stay exactly as they were, so existing filters
and the LLM-visible rendering are unaffected.

Deliberately not an LLM pass. On a 128-row corpus a confidently wrong filter
returns zero rows, and the user cannot tell that from "no exam scheduled".
Everything here either matches a pattern or leaves the field unset.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any



__all__ = [
    "canonical_fields",
    "row_identifiers",
    "filters_in",
    "semester_in",
    "group_in",
    "track_in",
    "date_shaped",
    "CANONICAL_KEYS",
    "ENUMERATING_KEYS",
]

CANONICAL_KEYS = (
    "date_iso", "date_md", "date_note", "weekday",
    "time_start", "time_end", "room", "course", "course_aliases", "examiners",
    "semester", "track", "course_group", "person",
)

# Rooms are written with confusable capitals: the 15/9 row of the 8th-semester
# table prints ΗΛ4 with a LATIN H. Folding Greek capitals that have a Latin twin
# sends both spellings to the same string (Λ has no twin, so ΗΛ4 and HΛ4 both
# become HΛ4). Applied to the room identifier, and to the query in
# identifiers.fold, so the two meet.
_ROOM_CONFUSABLES = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", "ABEZHIKMNOPTYX")

# The other direction, for text that is Greek prose with the occasional Latin
# capital typed into it. The schedule prints ΕΞΑΜΗΝΟ with a Greek Ο on seven
# pages and a LATIN O on two ("ΕΞΑΜΗΝO 4o", "ΕΞΑΜΗΝO 6ο"), which is invisible
# on the page and fatal to a [Α-Ω] character class.
_LATIN_CONFUSABLES = str.maketrans("ABEZHIKMNOPTYX", "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ")


def fold_room(value: str) -> str:
    """'Α..Φ.Ε' and 'Α.Φ.Ε.' and 'A.F.E.' all reach one spelling."""
    text = " ".join(str(value or "").split()).upper()
    text = re.sub(r"\.{2,}", ".", text).strip(" .")
    return text.translate(_ROOM_CONFUSABLES)


# A part that is a course name in its own right rather than a fragment: two or
# more words, or the curriculum marker this document uses for the older name.
_ALIAS_PART = re.compile(r"\S+\s+\S+|Π\.?Π\.?Σ")


def split_aliases(value: str) -> list[str]:
    """
    The alternative names a course cell lists.

    Both spellings the schedule uses land here: 'A / B' from a cell that printed
    the names on separate lines, and 'A/B' from one that fitted them on one. The
    full string stays in `course`, so nothing that already matched stops
    matching; these are additional names to match ON.

    A part that is not a plausible title on its own ('ΠΡΟΗΓΜΕΝΑ ΜΙΚΤΑ ΑΝΑΛΟΓΙΚΑ
    /ΨΗΦΙΑΚΑ ...' is one course, not two) is dropped rather than promoted.
    """
    text = " ".join(str(value or "").split())
    if "/" not in text:
        return []
    parts = [" ".join(p.split()) for p in text.split("/")]
    parts = [p for p in parts if p and _ALIAS_PART.search(p)]
    if len(parts) < 2:
        return []
    return list(dict.fromkeys(parts))

# --------------------------------------------------------------------------
# header aliases
# --------------------------------------------------------------------------


def _strip_accents(value: str) -> str:
    """Remove diacritics from a string."""
    return "".join(
        c for c in unicodedata.normalize("NFD", value)
        if unicodedata.category(c) != "Mn"
    )


def _norm_header(name: str) -> str:
    """ΗΜΕΡ/ΝΙΑ, Ημερ/νία and ΗΜΕΡΝΙΑ all collapse to the same key."""
    return re.sub(r"[^\w]", "", _strip_accents(str(name)).upper())


# Add a spelling here when a new document prints one; there is no need to
# reindex anything else.
#
# Matching is exact, not by prefix, and deliberately so. The guide's curriculum
# tables have an 'Ώρες Διδασκαλίας' column -- weekly teaching hours, values like
# '3+2'. Under prefix matching that would resolve to the `time` role and start
# writing time_start. Exact keys keep 'ΩΡΑ'/'ΩΡΕΣ' meaning exam time and leave
# 'ΩΡΕΣΔΙΔΑΣΚΑΛΙΑΣ' alone.
_ALIASES: dict[str, str] = {
    "ΗΜΕΡΝΙΑ": "date", "ΗΜΕΡΟΜΗΝΙΑ": "date", "ΗΜΝΙΑ": "date",
    "DATE": "date",
    "ΗΜΕΡΑ": "weekday", "DAY": "weekday",
    "ΩΡΑ": "time", "ΩΡΕΣ": "time", "TIME": "time",
    "ΑΙΘΟΥΣΑ": "room", "ΑΙΘΟΥΣΕΣ": "room", "ROOM": "room",
    "ΜΑΘΗΜΑ": "course", "ΜΑΘΗΜΑΤΑ": "course", "COURSE": "course",
    "ΕΞΕΤΑΣΤΗΣ": "examiners", "ΕΞΕΤΑΣΤΕΣ": "examiners",
    "ΔΙΔΑΣΚΩΝ": "examiners", "ΔΙΔΑΣΚΟΝΤΕΣ": "examiners",
    "ΕΞΑΜΗΝΟ": "semester", "SEMESTER": "semester",
    # People. staff.json splits the name in two; the guide's contact tables
    # print it as one column. Both have to reach the same canonical field, or
    # a question naming a lecturer has nothing exact to match on.
    "LASTNAME": "lastname", "ΕΠΩΝΥΜΟ": "lastname", "SURNAME": "lastname",
    "FIRSTNAME": "firstname", "ΟΝΟΜΑ": "firstname",
    "ΟΝΟΜΑΤΕΠΩΝΥΜΟ": "person", "NAME": "person", "FULLNAME": "person",
    # Added for the study guide. Its curriculum and contact tables print
    # headers no other document in the corpus uses, and until these existed
    # `grids.header_row` could not find a header row in either -- so both
    # tables were skipped and the guide produced prose records only. Exact
    # keys, per the note above: 'ΩΡΕΣΔΙΔΑΣΚΑΛΙΑΣ' must NOT resolve to the
    # `time` role, which is why prefix matching is not used here.
    "ΚΩΔΙΚΟΣΜΑΘΗΜΑΤΟΣ": "course_code", "ΚΩΔΙΚΟΣ": "course_code",
    "ΤΙΤΛΟΣΜΑΘΗΜΑΤΟΣ": "course", "ΤΙΤΛΟΣ": "course",
    "ECTS": "ects", "ΠΙΣΤΩΤΙΚΕΣΜΟΝΑΔΕΣ": "ects",
    "ΩΡΕΣΔΙΔΑΣΚΑΛΙΑΣ": "teaching_hours",
    "ΑΝΑΘΕΣΕΙΣ": "teachers", "ΑΝΑΘΕΣΗ": "teachers",
    "ΤΗΛΕΦΩΝΟΕΠΙΚΟΙΝΩΝΙΑΣ": "telephone", "ΤΗΛΕΦΩΝΟ": "telephone",
    "ΔΙΕΥΘΥΝΣΗΗΛΕΚΤΡΟΝΙΚΟΥΤΑΧΥΔΡΟΜΕΙΟΥ": "email", "EMAIL": "email",
}

_WEEKDAYS = {
    "ΔΕΥΤΕΡΑ": "ΔΕΥΤΕΡΑ", "ΤΡΙΤΗ": "ΤΡΙΤΗ", "ΤΕΤΑΡΤΗ": "ΤΕΤΑΡΤΗ",
    "ΠΕΜΠΤΗ": "ΠΕΜΠΤΗ", "ΠΑΡΑΣΚΕΥΗ": "ΠΑΡΑΣΚΕΥΗ", "ΣΑΒΒΑΤΟ": "ΣΑΒΒΑΤΟ",
    "ΚΥΡΙΑΚΗ": "ΚΥΡΙΑΚΗ",
}

_DATE_RE = re.compile(r"\b(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?:\s*[/.\-]\s*(\d{2,4}))?\b")

# Strict, no groups. Used ONLY by date_shaped(), which scans whole rows rather
# than a known date cell: '02.04' is an office number, '5/6' a ΔΜ/ECTS
# fraction, '9-12' a time slot, '31-32' a page range. A real date here either
# carries a year or has a day number that cannot be a small fraction.
_DATE_SHAPED_RE = re.compile(
    r"\b\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}\b"   # 7/9/2026, 2-9-26
    r"|\b(?:[12]\d|3[01])\s*/\s*\d{1,2}\b"                  # 27/8 -- day > 12
)

_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*[-–—]\s*(\d{1,2})(?::(\d{2}))?\b")

_GROUP_RE = re.compile(r"\bΟΜΑΔΑ\s+([ΑΒ])\b")
_TRACK_RE = re.compile(r"\bΚΑΤΕΥΘΥΝΣ(?:Η|ΕΙΣ)\s*:?\s*(.+)$")

# Two timetable pages print the track as a bare heading, without the word
# ΚΑΤΕΥΘΥΝΣΗ. Keep this list deliberately exact: broad keyword inference here
# would misclassify a course title or the department masthead as a track.
_BARE_TRACKS = {
    "ΣΥΣΤΗΜΑΤΑ, ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ",
    "ΣΥΣΤΗΜΑΤΑ ΕΛΕΓΧΟΣ ΚΑΙ ΡΟΜΠΟΤΙΚΗ",
}


# --------------------------------------------------------------------------
# value parsing
# --------------------------------------------------------------------------

def _parse_date(value: str) -> tuple[str | None, str | None]:
    """
    Return (date_iso, date_md).

    `date_md` exists so that "στις 27/8" -- no year -- can still filter, which
    is how people actually refer to an exam period inside a single year.

    A cell like "Σε συνεννόηση με τον καθηγητή" has no date in it. It is left
    unset rather than guessed at, and preserved verbatim in `date_note`.
    """
    m = _DATE_RE.search(value or "")
    if not m:
        return None, None

    day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None, None

    date_md = f"{month:02d}-{day:02d}"
    if not year:
        return None, date_md

    y = int(year)
    if y < 100:
        y += 2000 if y < 70 else 1900
    return f"{y:04d}-{date_md}", date_md


def _parse_time(value: str) -> tuple[str | None, str | None]:
    """'15-18' and '9:30-12' both become zero-padded HH:MM, so they sort."""
    m = _TIME_RE.search(value or "")
    if not m:
        return None, None
    start_h, start_m, end_h, end_m = m.groups()
    if not (0 <= int(start_h) <= 23 and 0 <= int(end_h) <= 23):
        return None, None
    return (
        f"{int(start_h):02d}:{int(start_m or 0):02d}",
        f"{int(end_h):02d}:{int(end_m or 0):02d}",
    )


def semester_in(text: str) -> int | None:
    """
    The semester a heading or cell names, or None.

    Anchored on the word itself rather than on "first number in the string":
    "στις 21/9 στο 2ο εξάμηνο" must yield 2, not 21. The number adjacent to
    ΕΞΑΜΗΝ wins, on either side of it, and nothing further away counts.

    A bare "ανά εξάμηνο" or "από ποιο εξάμηνο" has no adjacent ordinal and
    correctly returns None, which is what keeps this off regulation questions.
    """
    # FIX: folded to Greek first. Two of the nine schedule pages print the
    # banner with a Latin O, so `[Α-Ω]*` stopped at it, semester_in returned
    # None, and those tables silently inherited a neighbouring page's banner
    # -- 7 rows of the 4th semester filed under the 2nd, and 7 of the 6th
    # under the 8th. No query for either semester could reach them.
    t = _strip_accents(str(text or "")).upper().translate(_LATIN_CONFUSABLES)
    at = t.find("ΕΞΑΜΗΝ")
    if at < 0:
        return None

    # Both spellings are TRIED, and the first that yields a plausible semester
    # wins.
    #
    # FIX 1: the forward pattern was `[Α-Ω]*\s*`, which cannot cross a Latin
    # letter. The 4th and 6th semester tables print "ΕΞΑΜΗΝ O 4o" -- the
    # ordinal Ο typed as a Latin O and separated by a space -- so
    # _LATIN_CONFUSABLES folded the letter but the character class still
    # stopped at it, and those tables came out with no semester at all.
    # Bounded at ten characters and non-greedy, so "ΕΞΑΜΗΝΟ ΚΑΤΕΥΘΥΝΣΗ ... 8"
    # cannot match across an unrelated word.
    #
    # FIX 2: the backward pattern was tried first and, if it matched, the
    # forward one was never reached -- even when what it had matched was
    # nonsense. Docling merges the masthead into the banner, giving
    # "ΠΡΟΓΡΑΜΜΑ ... ΣΕΠΤΕΜΒΡΙΟΥ 2026 ΕΞΑΜΗΝ O 4o", where the backward pattern
    # reads the tail of the YEAR as "26", finds 26 out of range and returns
    # None. Every table whose banner docling happened to merge lost its
    # semester, which is most of them.
    candidates = []
    m = re.search(r"(\d{1,2})\s*Ο?[ΥΣ]?\s*$", t[:at])       # "2ου ΕΞΑΜΗΝΟΥ"
    if m:
        candidates.append(int(m.group(1)))
    m = re.match(r"[Α-ΩA-Z\s]{0,10}?(\d{1,2})", t[at:])      # "ΕΞΑΜΗΝΟ 7ο"
    if m:
        candidates.append(int(m.group(1)))

    for n in candidates:
        if 1 <= n <= 10:
            return n
    return None


def group_in(text: str) -> str | None:
    """
    'ΟΜΑΔΑ Α' -> 'Α'.

    The A/B split is what the 7th-9th semester rules are stated in terms of --
    "τουλάχιστον 5 μαθήματα Α' Ομάδας" -- so it has to be filterable, not just
    present in the prose.
    """
    m = _GROUP_RE.search(_strip_accents(str(text or "")).upper())
    return m.group(1) if m else None


def track_in(text: str) -> str | None:
    """
    The κατεύθυνση a banner names, without the leading word.

    '7Ο ΕΞΑΜΗΝΟ' appears once per κατεύθυνση, so semester on its own does not
    identify a table. The pair does.
    """
    folded = " ".join(
        _strip_accents(str(text or "")).upper().split()
    ).strip(" ,")
    m = _TRACK_RE.search(folded)
    if not m:
        return folded if folded in _BARE_TRACKS else None
    name = " ".join(m.group(1).split()).strip(" ,")
    return name or None


def date_shaped(text: str) -> bool:
    """
    Does this text contain something that looks like a date at all?

    Used by the ingest health check to find rows whose date was visible and
    not captured. Intentionally the same pattern the parser uses, so the check
    cannot flag something the parser had no chance of reading. It does mean a
    numbered clause like "8.5" reads as a date; table records rarely carry
    those, but that is the direction the false positives go.
    """
    return bool(_DATE_SHAPED_RE.search(text or ""))


def _split_examiners(value: str) -> list[str]:
    """
    'ΑΝΤΩΝΑΚΟΠΟΥΛΟΣ/ΔΕΝΑΖΗΣ ΚΟΥΛΟΥΡΙΔΗΣ/ΚΩΤΣΟΠΟΥΛΟΣ' is four people.

    Slash is the reliable separator, but the source also uses a bare space
    between surnames. Splitting on space unconditionally would break
    'ΜΠΙΡΜΠΑΣ Μ.' into a name and an initial, so a space only separates when
    both sides look like surnames rather than initials.
    """
    out: list[str] = []
    for part in re.split(r"[/,;]", value or ""):
        tokens = [t.strip(" .") for t in part.split() if t.strip(" .")]
        if not tokens:
            continue
        current: list[str] = []
        for token in tokens:
            if current and len(token) >= 4:
                out.append(" ".join(current))
                current = [token]
            else:
                current.append(token)
        if current:
            out.append(" ".join(current))
    return [n for n in dict.fromkeys(out) if len(n) >= 2]


# --------------------------------------------------------------------------
# ingest side
# --------------------------------------------------------------------------

def canonical_fields(
    fields: dict[str, str],
    captions: list[str] | None = None,
) -> dict[str, Any]:
    """
    Stable keys derived from one table row's printed columns.

    Returns only what could be parsed. An unparseable date leaves `date_iso`
    absent and the original text in `date_note`, which is a fact the LLM can
    still answer from ("σε συνεννόηση με τον καθηγητή") even though no filter
    will ever match it.

    `captions` are the table's own banner rows, passed in by _record_chunks --
    'ΚΑΤΕΥΘΥΝΣΗ ΕΠΙΚΟΙΝΩΝΙΕΣ', '7Ο ΕΞΑΜΗΝΟ', 'ΟΜΑΔΑ Α'. They are the only
    trusted source for semester, track and group; see the note below.
    """
    by_role: dict[str, str] = {}
    for name, value in (fields or {}).items():
        role = _ALIASES.get(_norm_header(name))
        if role and str(value).strip() and role not in by_role:
            by_role[role] = str(value).strip()

    out: dict[str, Any] = {}

    raw_date = by_role.get("date", "")
    if raw_date:
        date_iso, date_md = _parse_date(raw_date)
        if date_iso:
            out["date_iso"] = date_iso
        if date_md:
            out["date_md"] = date_md
        if not date_md:
            out["date_note"] = raw_date

    weekday = _WEEKDAYS.get(_strip_accents(by_role.get("weekday", "")).upper())
    if weekday:
        out["weekday"] = weekday

    start, end = _parse_time(by_role.get("time", ""))
    if start:
        out["time_start"] = start
        out["time_end"] = end

    if by_role.get("room"):
        out["room"] = by_role["room"]
    if by_role.get("course_code"):
        out["course_code"] = by_role["course_code"]
    if by_role.get("ects"):
        out["ects"] = by_role["ects"]
    if by_role.get("teaching_hours"):
        out["teaching_hours"] = by_role["teaching_hours"]
    if by_role.get("teachers"):
        out["teachers"] = by_role["teachers"]
    if by_role.get("telephone"):
        out["telephone"] = by_role["telephone"]
    if by_role.get("email"):
        out["email"] = by_role["email"]
    if by_role.get("course"):
        out["course"] = by_role["course"]
        aliases = split_aliases(by_role["course"])
        if aliases:
            out["course_aliases"] = aliases

    examiners = _split_examiners(by_role.get("examiners", ""))
    if examiners:
        out["examiners"] = examiners

    # A staff row is addressed by name the way an exam row is addressed by
    # examiner. Without this the person is in the text but not in
    # `identifiers`, so the vocabulary leg can never pin them and a question
    # naming one lecturer competes with the whole directory on similarity.
    person = by_role.get("person")
    if not person:
        parts = [by_role.get("lastname"), by_role.get("firstname")]
        person = " ".join(p for p in parts if p)
    if person:
        out["person"] = person

    # Semester, track and group come from the table's own banner rows, or from
    # an explicit column -- never from the chunker's heading stack. That stack
    # persists across unrelated content (a staff directory inherits the last
    # course code seen), so a table can sit under a heading that contradicts
    # its own banner. Absent is recoverable; wrong is not.
    for caption in captions or ():
        if "track" not in out:
            track = track_in(caption)
            if track:
                out["track"] = track
        if "course_group" not in out:
            group = group_in(caption)
            if group:
                out["course_group"] = group

    semester = semester_in(by_role.get("semester", ""))
    if semester is None:
        for caption in captions or ():
            semester = semester_in(caption)
            if semester is not None:
                break
    if semester is not None:
        out["semester"] = semester

    return out


def row_identifiers(canonical: dict[str, Any]) -> list[str]:
    """
    Exact-match tokens for this row, for the identifier retrieval leg.

    Surnames go in accent-stripped uppercase so that a question typed with
    accents ('Καζάκος') reaches a cell printed without them ('ΚΑΖΑΚΟΣ').
    Uppercasing also folds the final sigma, so 'Καζάκος' and 'ΚΑΖΑΚΟΣ' agree.

    Track and group are deliberately absent. They are broad categories rather
    than record identifiers, and pinning every row of a κατεύθυνση on the word
    would drown the pool.
    """
    out: set[str] = set()
    for name in canonical.get("examiners") or []:
        folded = _strip_accents(name).upper()
        if len(folded) >= 3:
            out.add(folded)

    person = canonical.get("person")
    if person:
        folded = _strip_accents(str(person)).upper()
        if len(folded) >= 3:
            out.add(folded)
            # Surname alone, because questions say "ώρες Πυργιώτη" rather than
            # the full name as the directory prints it. Short tokens are left
            # out: an initial would pin half the corpus.
            for token in folded.split():
                if len(token) >= 4:
                    out.add(token)

    if canonical.get("date_iso"):
        out.add(canonical["date_iso"])
    if canonical.get("room"):
        folded = fold_room(_strip_accents(str(canonical["room"])))
        for token in re.split(r"[\s/]+", folded):
            if len(token) >= 3:
                out.add(token)
    return sorted(out)


# --------------------------------------------------------------------------
# query side
# --------------------------------------------------------------------------

# Only fires on an explicit date or a named weekday. Anything vaguer -- "next
# week", "soon" -- is left to ordinary retrieval, because a filter that
# guesses wrong returns nothing and reads as "no exam scheduled".
_QUERY_DATE_RE = _DATE_RE
_QUERY_WEEKDAY_RE = re.compile(
    "|".join(sorted(_WEEKDAYS, key=len, reverse=True)), re.IGNORECASE
)

# Filters that make a question exhaustive -- "everything on this day". A
# semester on its own narrows a topic without asking for an enumeration, and
# the caller uses this to decide whether structured hits should jump the
# reranker or merely join the pool.
ENUMERATING_KEYS = frozenset({
    "date_iso", "date_md", "weekday",
    "date_iso__gte", "date_iso__lte", "date_md__gte", "date_md__lte",
})

# Greek month names, accented or not, nominative or genitive. "μετά τις 20
# Σεπτεμβρίου" is how a student writes a range; _DATE_RE only sees 20/9.
_MONTHS = {
    "ΙΑΝΟΥΑΡΙ": 1, "ΦΕΒΡΟΥΑΡΙ": 2, "ΜΑΡΤΙ": 3, "ΑΠΡΙΛΙ": 4,
    "ΜΑΙ": 5, "ΙΟΥΝΙ": 6, "ΙΟΥΛΙ": 7, "ΑΥΓΟΥΣΤ": 8,
    "ΣΕΠΤΕΜΒΡΙ": 9, "ΟΚΤΩΒΡΙ": 10, "ΝΟΕΜΒΡΙ": 11, "ΔΕΚΕΜΒΡΙ": 12,
}
_MONTH_DATE_RE = re.compile(
    r"(\d{1,2})\s+(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\w*",
)

# Which side of the named date the question wants. Checked against the text
# BEFORE the date, so "μετά τις 20 Σεπτεμβρίου" and "πριν από τις 20/9" both
# resolve, and a bare date stays an equality filter.
_ARTICLE = r"\s*(ΑΠΟ\s*)?(ΤΙΣ|ΤΗΝ|ΤΟ|ΤΗ)?\s*$"
_AFTER_RE = re.compile(r"(ΜΕΤΑ|ΥΣΤΕΡΑ|ΑΠΟ)" + _ARTICLE)
_BEFORE_RE = re.compile(r"(ΠΡΙΝ|ΜΕΧΡΙ|ΕΩΣ|ΩΣ)" + _ARTICLE)

# Vocabulary that marks a question as being about the exam schedule rather
# than the regulations. A semester alone narrows a topic; a semester plus one
# of these is asking to enumerate rows. Without the second half, "Τι δηλώνω
# στο 9ο εξάμηνο" would pull 50 curriculum rows ahead of the rule that
# answers it.
_SCHEDULE_RE = re.compile(
    r"ΕΞΕΤΑ(ΣΗ|ΣΕΙΣ|ΖΟΝΤΑΙ|ΣΤΙΚ)|ΠΕΦΤ|ΠΡΟΓΡΑΜΜΑ ΕΞΕΤ|ΑΙΘΟΥΣ|ΩΡΑ|ΗΜΕΡΑ|"
    r"ΜΕΡΑ|ΗΜΕΡΟΜΗΝΙ|ΦΟΡΤΩΜΕΝ|ΔΙΝΟΥΜΕ|ΔΙΝΩ"
)


# Questions that are answered by computing over the rows rather than by
# finding them. No amount of retrieval fixes these: handing the model all 133
# schedule rows and asking which day is busiest gets a plausible guess, not a
# count. The aggregate runs in SQL and the rows it selects are what the model
# then describes.
AGGREGATES = ("date_bounds", "busiest_day")

_BOUNDS_RE = re.compile(
    r"ΠΡΩΤΗ.{0,40}ΤΕΛΕΥΤΑΙΑ|ΤΕΛΕΥΤΑΙΑ.{0,40}ΠΡΩΤΗ"
    r"|ΠΟΤΕ.{0,20}ΑΡΧΙΖΕΙ.{0,40}(ΤΕΛΕΙΩΝΕΙ|ΛΗΓΕΙ)"
    r"|(ΑΡΧΗ|ΕΝΑΡΞΗ).{0,30}(ΤΕΛΟΣ|ΛΗΞΗ)"
)
_BUSIEST_RE = re.compile(
    r"ΠΙΟ ΦΟΡΤΩΜΕΝ|ΠΙΟ ΠΥΚΝ|ΠΙΟ ΒΑΡΙ"
    r"|(ΠΕΡΙΣΣΟΤΕΡΕΣ|ΠΙΟ ΠΟΛΛΕΣ) ΕΞΕΤΑΣΕΙΣ"
)


def aggregate_in(query: str) -> str | None:
    """
    The aggregate a question is asking for, or None.

    Deliberately narrow. A wrong aggregate answers a question nobody asked
    with total confidence, which is worse than falling back to ordinary
    retrieval and saying less.
    """
    text = _strip_accents(query or "").upper()
    if _BOUNDS_RE.search(text):
        return "date_bounds"
    if _BUSIEST_RE.search(text):
        return "busiest_day"
    return None


RANGE_SUFFIXES = ("__gte", "__lte")


def equality_keys(filters: dict[str, str]) -> set[str]:
    """The filters that name a value rather than a bound."""
    return {k for k in filters if not k.endswith(RANGE_SUFFIXES)}


def wants_full_list(query: str, filters: dict[str, str]) -> bool:
    """
    Should the answer enumerate every passage it was given?

    Stricter than is_enumerating: a bound on its own does not qualify. "μετά
    τις 22/6/2026" in a question about whether the schedule has been revised
    selects every row in the corpus, and telling the model those rows are the
    complete answer turned a correct "I cannot know" into a confident list of
    26 exams under the heading "the schedule HAS changed".

    A bound alongside a named value ("2ου εξαμήνου μετά τις 20 Σεπτεμβρίου")
    still qualifies -- there the bound narrows something real.
    """
    if aggregate_in(query):
        return True
    if not equality_keys(filters):
        return False
    return is_enumerating(query, filters)


def is_enumerating(query: str, filters: dict[str, str]) -> bool:
    """
    Does this question want every matching row rather than the best few?

    A date or weekday always does. A semester does only alongside schedule
    vocabulary -- that is the distinction ENUMERATING_KEYS could not express,
    and the reason "πιο φορτωμένη μέρα για το 8ο εξάμηνο" came back with one
    day out of four.
    """
    if filters.keys() & ENUMERATING_KEYS:
        return True
    if aggregate_in(query):
        return True
    if "semester" in filters:
        return bool(_SCHEDULE_RE.search(_strip_accents(query or "").upper()))
    return False


def filters_in(query: str) -> dict[str, str]:
    """
    Metadata equality filters implied by the question, or {}.

    Exhaustive-answer questions ("τι εξετάσεις έχω στις 27/8;") need every
    matching row, not the six most similar ones. This is what tells the
    retriever such a question was asked.

    Predicates accumulate: "μαθήματα 9ου εξαμήνου στις 9/9" is one query with
    two constraints, and returning only the first of them is how a
    nine-course day comes back as five.

    Room is deliberately absent. Room cells are not atomic ("ΚΥΠΕΣ ΗΛ6/ΗΛ7"),
    so an equality filter silently drops the compound ones; rooms are reached
    through the identifier leg instead.
    """
    if not query:
        return {}

    out: dict[str, str] = {}

    m = _QUERY_DATE_RE.search(query)
    named = _MONTH_DATE_RE.search(_strip_accents(query).upper())

    if m:
        date_iso, date_md = _parse_date(m.group(0))
        bound = _bound_before(query, m.start())
        if bound and date_iso:
            out[f"date_iso__{bound}"] = date_iso
        elif date_iso:
            out["date_iso"] = date_iso
        elif date_md:
            out["date_md"] = date_md
    elif named:
        day, month = int(named.group(1)), _MONTHS[named.group(2)]
        if 1 <= day <= 31:
            # No year is named, so none is invented -- same contract as
            # _parse_date. date_md is "MM-DD", which sorts chronologically
            # within a year, so it bounds a range just as well as date_iso.
            date_md = f"{month:02d}-{day:02d}"
            bound = _bound_before(query, named.start())
            out[f"date_md__{bound}" if bound else "date_md"] = date_md

    if "date_iso" not in out and "date_md" not in out:
        w = _QUERY_WEEKDAY_RE.search(_strip_accents(query).upper())
        if w:
            weekday = _WEEKDAYS.get(w.group(0).upper())
            if weekday:
                out["weekday"] = weekday

    semester = semester_in(query)
    if semester is not None:
        out["semester"] = str(semester)

    return out


def _bound_before(query: str, at: int) -> str | None:
    """'gte' / 'lte' / None, from the words immediately preceding the date."""
    lead = _strip_accents(query[:at]).upper()
    if _AFTER_RE.search(lead):
        return "gte"
    if _BEFORE_RE.search(lead):
        return "lte"
    return None
