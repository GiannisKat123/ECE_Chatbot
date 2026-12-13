"""
Counting, superlatives, exhaustive lists and absence questions.

Retrieval returns TOP_K passages ranked by similarity. That is the wrong shape
for four kinds of question, and no amount of reranking fixes it:

    count        "πόσα μέλη έχει η Διεθνής Συμβουλευτική Επιτροπή;"
    superlative  "ποια είναι η πρώτη εξέταση της περιόδου;"
    exhaustive   "ποια μαθήματα Ομάδας Α έχει η κατεύθυνση X στο 7ο;"
    absence      "ποιο εργαστήριο δεν έχει διευθυντή;"

All four need EVERY matching record, not the ten most similar. The observed
failures are exactly what that mismatch predicts: counted 5 of 6, returned the
28/8 exam while four exams sat on 27/8, named a lab that does have a director.
The model was not wrong about the passages it saw -- it never saw the rest.

This module decides whether a question is one of those, extracts the filters
it names, and pulls the full matching set out of DocumentChunk. The result is
prepended to the retrieved context as an authoritative block.

Detection is deliberately conservative. A false positive costs one database
query and a slightly longer prompt; a false negative just leaves the question
on the ordinary retrieval path, which is where it is today.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from funcs import structured

log = logging.getLogger(__name__)

Operation = Literal["count", "list", "first", "last", "missing",
                    "present", "duplicate", "distinct"]


# Every dash variant folded to a plain hyphen.
#
# The study guide prints "ΑΠΕ-ΥΨΗΛΕΣ ΤΑΣΕΙΣ" with U+002D; the question types
# "ΑΠΕ–Υψηλές Τάσεις" with U+2013. Those are different strings, so _resolve's
# containment test failed, no `track` filter was applied, and the Ομάδα Α
# listing spanned every specialisation instead of one. The stored data was
# correct the whole time -- Ομάδα Α really is exactly ΒΚ701, ΒΚ702, ΒΚ704.
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")


def _fold(text: str) -> str:
    """Lowercase, strip accents, normalise dashes and collapse whitespace."""
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", stripped.translate(_DASHES)).strip()


def _strip_accents(text: str) -> str:
    """Strip accents but KEEP case, for building ILIKE needles."""
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


# A question that explicitly wants former staff. Only then is teaching_status
# left unfiltered; see the note in run().
_ASKS_FORMER = re.compile(r"ομοτιμ|επιτιμ|αφυπηρετ|παλαιοτερ|πρωην|ιστορικ")

# A question about the table rather than about current staff.
_ABOUT_RECORDS = re.compile(r"εγγραφ|κατανεμ|κατανομ|συνολικα|ολο το προσωπικ")

# "Πόσες κατευθύνσεις υπάρχουν", "ποιες αίθουσες χρησιμοποιούνται" -- questions
# about the SHAPE of the corpus, answered by counting DISTINCT values rather
# than rows. count(kind=curriculum_row) returns the number of table rows, which
# is not the number of specialisations; the eval answered 4 where there are 8.
_DISTINCT_KEYS: tuple[tuple[str, str], ...] = (
    (r"κατευθυνσ|specialisation|specialization", "track"),
    (r"\bαιθουσ\w*|\brooms?\b", "room"),
    (r"ημερομηνι\w*|\bdates?\b", "date"),
    (r"εξεταστικ\w+ περιοδ|exam periods?", "exam_period"),
    (r"τομ(?:εας|εις|εων)|divisions?", "lab"),
    (r"ομαδ\w*|groups?", "group"),
)

# The question asks how many / which DISTINCT values exist.
_ASKS_DISTINCT = re.compile(
    r"\bποσ[εοα]\w*\s+(?:διαφορετικ\w+\s+)?(?:κατευθυνσ|αιθουσ|τομ|ομαδ|περιοδ)"
    r"|\bποι[εα]ς\s+(?:κατευθυνσ|αιθουσ|ημερομηνι|περιοδ)"
    r"|\bhow many (?:different )?(?:specialisation|specialization|room|division)"
    r"|\bwhich (?:rooms?|dates?|specialisations?)\b"
)


def _distinct_key(folded: str) -> str | None:
    """Metadata key a 'how many different X' question counts, or None."""
    for pattern, key in _DISTINCT_KEYS:
        if re.search(pattern, folded):
            return key
    return None


# Staff categories are asked for by ACRONYM and stored spelled out. The
# diagnostic printed the five stored values:
#
#     'Μέλη Διδακτικού Ερευνητικού Προσωπικού'          <- ΔΕΠ
#     'Μέλη Εργαστηριακού Διδακτικού Προσωπικού'        <- ΕΔΙΠ
#     'Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού'  <- ΕΤΕΠ
#     'Ομότιμοι Καθηγητές'
#     'Διοικητικό Προσωπικό'
#
# None of them contains the string "ΔΕΠ", so _resolve's containment test could
# never match "πόσα μέλη ΔΕΠ...". The aggregate then ran with no category
# filter at all and answered a question about teaching staff with the
# Γραμματεία. Matched on the stored SPELLING rather than hardcoding the full
# strings, so a re-worded export still resolves.
_CATEGORY_SYNONYMS: tuple[tuple[str, str], ...] = (
    (r"\bε\.?δ\.?ι\.?π\.?\b|\bεδιπ\b|εργαστηριακου διδακτικου", "Εργαστηριακού Διδακτικού"),
    (r"\bε\.?τ\.?ε\.?π\.?\b|\bετεπ\b|ειδικου τεχνικου", "Ειδικού Τεχνικού"),
    (r"\bδ\.?ε\.?π\.?\b|\bδεπ\b|διδακτικου ερευνητικου", "Διδακτικού Ερευνητικού"),
    (r"ομοτιμ", "Ομότιμοι"),
    (r"διοικητικ|γραμματει", "Διοικητικό"),
)


def _category_synonym(folded: str) -> str | None:
    """
    The distinctive fragment of the staff category a question names.

    Returns a SUBSTRING of the stored value, not the whole string, and relies
    on structured.CONTAINS routing staff_category through ILIKE. Matching a
    fragment survives the wording drifting between exports; matching the whole
    string does not.
    """
    for pattern, fragment in _CATEGORY_SYNONYMS:
        if re.search(pattern, folded):
            return fragment
    return None


# --------------------------------------------------------------------------
# intent
# --------------------------------------------------------------------------
#
# Patterns run against the accent-folded question, so each needs writing once
# rather than once per accentuation.

_COUNT = re.compile(r"\bποσ[αεοι]\w*\b|\bαριθμος\b")

# "πόσα" followed by a UNIT asks for a quantity stored in one record, not for
# a count of records: "πόσα ECTS έχει η πρακτική", "πόσο διαρκεί μια εξέταση",
# "πόσες φορές μπορώ να αλλάξω κατεύθυνση". Retrieval answers those well and
# an aggregate block would prepend a row count as if it were the answer --
# twelve questions currently scoring 1.0 regressed on exactly this.
_COUNT_UNIT = re.compile(
    r"\bποσ\w*\s+(?:ects|διδακτικ\w*|πιστωτικ\w*|μοναδ\w*|ωρ[εα]\w*|"
    r"χρον\w*|ημερ\w*|φορ[εα]\w*|λεπτ\w*|μηνες|εβδομαδ\w*|βαθμ\w*)"
    r"|\bποσο\s+(?:διαρκει|συχνα|χρειαζ|κοστιζ|μεσολαβ)"
    r"|\bμεχρι\s+ποσ"
)
_FIRST = re.compile(r"\bπρωτ[ηοα]\w*\b|\bνωριτερ\w*\b|\bενωρι\w*\b")
_LAST = re.compile(r"\bτελευται[αοη]\w*\b|\bαργοτερ\w*\b")

# "which X does NOT have Y" -- the negation has to be near a verb of having,
# or "δεν" in an ordinary sentence ("δεν ξέρω αν...") would trigger it.
# English included: the eval asks "which courses have no scheduled date at all"
# and "which lab does Professor X direct". Greek-only patterns made detect()
# return None for those, so they never reached the database and were answered
# from ten retrieved passages -- the exact failure this module exists to stop.
_MISSING = re.compile(
    r"\bδεν\s+(?:εχ\w+|διαθετ\w+|υπαρχ\w+|φερ\w+)"
    r"|\b(?:have|has|with)\s+no\b|\bwithout\s+(?:a|an|any)\b"
    r"|\bmissing\b|\black(?:s|ing)?\b|\bnot\s+(?:set|recorded|listed|specified)\b"
)

# "which X HAVE a Y recorded" -- a presence question, the mirror of _MISSING.
_PRESENT = re.compile(
    r"\bεχουν\s+\w*\s*(?:καταγεγραμμεν\w+|συμπληρωμεν\w+|δηλωμεν\w+)"
    r"|\b(?:καταγεγραμμεν|συμπληρωμεν)\w+\s+(?:στα δεδομενα|στη βαση)"
    r"|\bδιαθετουν\b"
    r"|\bwhich\s+\w+\s+have\s+(?:a|an|their)?\s*\w+\s+(?:recorded|listed|set)\b"
)

# A collision: two records sharing one value.
_DUPLICATE = re.compile(
    r"\b(?:το\s+)?ιδι[οα]\s+(?:συνδεσμ|link|email|τηλεφων|αναγνωριστικ|url|προφιλ)"
    r"|\bκοιν[οή]\s+(?:συνδεσμ|email|τηλεφων)"
    r"|\bsame\s+(?:link|url|email|phone|profile|identifier)\b"
    r"|\bduplicate\w*\b"
)

# Exhaustive enumeration. `ποια/ποιες/ποιοι + plural noun` is the common form;
# "όλα", "όλες", "κάθε" and "λίστα" are explicit.
_LIST = re.compile(
    r"\bολ[αεηοι]\w*\b|\bκαθε\b|\bλιστα\b|\bαπαριθμ\w+|"
    r"\bποι[αεο]\s+\w*(?:ματα|σεις|τες|ριες|νοι|ρια|ουν)\b"
)


@dataclass
class Intent:
    """
    A counting / listing question translated into an operation over metadata.

    Attributes:
        operation:   What to compute (count, list, first, last, missing, ...).
        filters:     Metadata filters taken from the question.
        missing_key: For 'missing': the field whose absence is asked about.
        sort_key:    For 'first' / 'last': the field to order by.
    """
    operation: Operation
    filters: dict[str, Any] = field(default_factory=dict)
    # Which metadata key `missing` asks about ("ποιο εργαστήριο δεν έχει
    # διευθυντή" -> the director field).
    missing_key: str | None = None
    # What `first`/`last` order by.
    sort_key: str = "date"

    def describe(self) -> str:
        """Short text form of the intent, for logs."""
        bits = [f"{k}={v}" for k, v in self.filters.items()]
        return f"{self.operation}({', '.join(bits) or 'no filter'})"


# --------------------------------------------------------------------------
# filters
# --------------------------------------------------------------------------

_SEMESTER = re.compile(r"\b(\d{1,2})\s*ο[υς]?\s+εξαμην")
_YEAR = re.compile(r"\b(\d{1,2})\s*ο[υς]?\s+ετ(?:ος|ους)")
_ROOM = re.compile(r"\b(?:αιθουσα|αιθουσες)\s+([α-ω]{1,3}\s?\d{1,2})\b")
_DAY = re.compile(r"\b(δευτερα|τριτη|τεταρτη|πεμπτη|παρασκευη|σαββατο|κυριακη)\b")
_DATE = re.compile(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})\b")

# Question words that map onto a record kind. A question naming exams should
# not also count staff records.
# English needles alongside the Greek. Detection ran on Greek only, so an
# English question resolved no `kind`, `filters` came back empty, and the
# no-filter guard below discarded the intent -- which is why "which courses have
# no scheduled date at all" never reached the database.
#
# `exam` is checked first, so "scheduled date" claims that question rather than
# the bare word "courses" sending it to curriculum_row.
_KIND_WORDS = {
    "exam": ("εξετασ", "εξεταστικ", "εξεταστη", "αιθουσα", "προγραμμα εξετ",
             "exam", "examination", "scheduled date", "exam period", "sat on"),
    "staff": ("μελη δεπ", "καθηγητ", "διδασκ", "προσωπικ", "εργαστηρι", "τομεα",
              "faculty", "staff member", "professor", "lecturer", "division"),
    "curriculum_row": ("μαθημα", "μαθηματα", "ects", "κατευθυνση", "ομαδα",
                       "course", "courses", "credits", "specialisation",
                       "specialization", "track"),
}


def _start_hour(meta: dict) -> int:
    """
    Exam start hour, for ordering rows that share a date.

    `start_hour` is set by the exam parser but is absent on any row whose time
    cell did not parse. Those sort last rather than first: an unparsed time is
    unknown, and claiming it is the earliest slot of the day is exactly the kind
    of confident wrong answer this module exists to stop.
    """
    raw = meta.get("start_hour")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 99


# "Ομάδα Α" / "Ομάδας Β" / "Α' ομάδας", against the accent-folded question.
_GROUP = re.compile(r"\bομαδ\w*\s+([αβ])\b|\b([αβ])['΄’]\s*ομαδ\w*")


def _resolve(session, folded: str, key: str, min_len: int = 4,
             **scope: Any) -> str | None:
    """
    Match a value named in the question against the values actually stored.

    Against `structured.distinct` rather than a hardcoded list, because these
    strings are whatever the source document printed and only the corpus knows
    them. The question says "κατεύθυνση Επικοινωνίες" or "Τομέας Συστημάτων και
    Αυτομάτου Ελέγχου"; the stored value may be shorter, longer or differently
    cased, so the test is containment in either direction on the folded forms.

    Short values (ΔΕΠ, ΕΔΙΠ) are matched on word boundaries instead, or "δεπ"
    would hit inside unrelated words.

    Returns None on anything ambiguous. A wrong filter is worse than no filter:
    it turns a superset answer into an empty one, and an empty structured block
    reads as "there are none".
    """
    try:
        known = structured.distinct(session, key, **scope)
    except Exception:
        return None

    hits = []
    for value in known:
        folded_value = _fold(value)
        if not folded_value:
            continue
        if len(folded_value) < min_len:
            if re.search(rf"\b{re.escape(folded_value)}\b", folded):
                hits.append(value)
            continue
        # Spaces around a hyphen differ between the table and normal prose
        # ("ΑΠΕ-ΥΨΗΛΕΣ" vs "ΑΠΕ - Υψηλές"), so compare with them squeezed out.
        tight_value = re.sub(r"\s*-\s*", "-", folded_value)
        tight_query = re.sub(r"\s*-\s*", "-", folded)
        if tight_value in tight_query or tight_query in tight_value:
            hits.append(value)

    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        # Prefer the longest match: a short stored name can be a substring of a
        # longer one, and the longer one is the more specific claim.
        hits.sort(key=lambda v: len(_fold(v)), reverse=True)
        if len(_fold(hits[0])) > len(_fold(hits[1])):
            return hits[0]
    return None


# A capitalised Greek surname in the question, for examiner/teacher lookups.
# Deliberately crude: a miss just means no extra filter.
_SURNAME = re.compile(r"\b([Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{4,})")
_SURNAME_STOP = frozenset({
    "ποιος", "ποια", "ποιο", "ποιες", "ποιοι", "ποσες", "ποσα", "ποσοι",
    "εξεταση", "εξετασεις", "μαθημα", "μαθηματα", "τομεας", "τμημα",
    "καθηγητης", "διδασκων", "εξεταστης", "σεπτεμβριου", "περιοδου",
})


def _surname_in(question: str) -> str | None:
    """
    The surname a question is asking about, in nominative-ish stem form.

    Greek declension means the question says "ο Μητρονίκας" but a metadata value
    may hold "Μητρονίκα". The last two characters are dropped for the same
    reason conflicts._mentions drops them, and the result is used as an ILIKE
    needle rather than an equality test.
    """
    for m in _SURNAME.finditer(question):
        word = m.group(1)
        if _fold(word) in _SURNAME_STOP:
            continue
        return word[:-2] if len(word) > 6 else word
    return None


def _filters_from(question: str) -> dict[str, Any]:
    """Metadata filters (group, semester, kind, ...) recognised in the question."""
    folded = _fold(question)
    out: dict[str, Any] = {}

    m = _GROUP.search(folded)
    if m:
        # Folded to lowercase unaccented Greek; the stored value is the
        # uppercase Greek letter the parser wrote.
        letter = (m.group(1) or m.group(2)).upper()
        out["group"] = {"A": "Α", "B": "Β"}.get(letter, letter)

    m = _SEMESTER.search(folded)
    if m:
        out["semester"] = int(m.group(1))
    else:
        y = _YEAR.search(folded)
        if y:
            # A year covers two semesters, which a single equality filter
            # cannot express -- left out rather than guessing one of them.
            log.debug("Year mentioned but not filterable as a single semester")

    m = _DAY.search(folded)
    if m:
        # Stored uppercase and unaccented by the exam parser (GREEK_DAYS).
        out["day"] = m.group(1).upper()

    m = _ROOM.search(folded)
    if m:
        out["room"] = m.group(1).replace(" ", "").upper()

    m = _DATE.search(question)
    if m:
        d, mo, y = m.groups()
        out["date"] = f"{y}-{int(mo):02d}-{int(d):02d}"

    # Kind last: it is the coarsest filter and the most likely to be wrong, so
    # only set it when nothing more specific already narrowed the set.
    for kind, needles in _KIND_WORDS.items():
        if any(n in folded for n in needles):
            out.setdefault("kind", kind)
            break

    return out


def detect(question: str) -> Intent | None:
    """
    Is this an aggregate question, and over what?

    Returns None for everything ordinary retrieval already handles well.
    """
    folded = _fold(question)

    # Duplicate before missing: "δεν έχουν διαφορετικό σύνδεσμο" would match
    # both, and the collision reading is the specific one.
    if _ASKS_DISTINCT.search(folded) and _distinct_key(folded):
        operation: Operation = "distinct"
    elif _DUPLICATE.search(folded):
        operation = "duplicate"
    elif _PRESENT.search(folded):
        operation = "present"
    elif _MISSING.search(folded):
        operation = "missing"
    elif _COUNT.search(folded) and not _COUNT_UNIT.search(folded):
        operation = "count"
    elif _FIRST.search(folded):
        operation = "first"
    elif _LAST.search(folded):
        operation = "last"
    elif _LIST.search(folded):
        operation = "list"
    else:
        return None

    filters = _filters_from(question)

    # A count or a list with NO filter at all would return the whole corpus.
    # "πόσα μαθήματα υπάρχουν" is a real question, but answering it from an
    # unfiltered scan of every chunk is worse than not answering: the number
    # would be chunk count, not course count. Superlatives are exempt because
    # "the first exam of the period" is genuinely corpus-wide, and `kind`
    # alone bounds it.
    # `duplicate` is exempt: "which two share a Scholar link" is corpus-wide by
    # nature and the key itself bounds the scan.
    if operation in ("count", "list", "missing", "present") and not filters:
        log.debug("Aggregate intent with no filters; leaving to retrieval")
        return None

    # A superlative needs a set with a sortable field. Only exam records carry
    # a reliable `date`; "πότε έγινε η τελευταία αξιολόγηση" is a single fact
    # in prose, and ordering an arbitrary set by a field most rows lack
    # produces a confident answer from whichever three rows happened to have
    # one.
    if operation in ("first", "last") and filters.get("kind") != "exam":
        log.debug("Superlative outside exam records; leaving to retrieval")
        return None

    return Intent(operation=operation, filters=filters)


# --------------------------------------------------------------------------
# execution
# --------------------------------------------------------------------------

# Which metadata field orders a superlative, per kind.
_SORT_KEYS = {"exam": "date", "curriculum_row": "semester"}

# What to show per row, per kind. Ordered, because a list of forty rows is
# only readable if every row has the same shape.
_ROW_FIELDS = {
    "exam": ("course", "date", "day", "time", "room", "examiners", "semester"),
    "staff": ("title", "staff_rank", "lab", "email", "telephone", "office"),
    "curriculum_row": ("course_code", "course", "semester", "track", "ects", "hours"),
    "webpage": ("title", "section"),
}
_DEFAULT_FIELDS = ("title", "section", "pages")


def _row(metadata: dict, kind: str | None) -> str:
    """
    One-line summary of a record for listing answers, using the fields relevant to its kind.
    """
    fields = _ROW_FIELDS.get(kind or "", _DEFAULT_FIELDS)
    parts = [str(metadata[f]) for f in fields if metadata.get(f) not in (None, "")]
    return " | ".join(parts) if parts else str(metadata.get("title") or "?")


def run(session: Session, question: str) -> str | None:
    """
    Answer the aggregate part of the question from the table, as a context
    block. Returns None when the question is not aggregate, or when nothing
    matches.

    Never raises: any failure leaves the question on the ordinary retrieval
    path, which is exactly where it is without this module.
    """
    intent = detect(question)
    if intent is None:
        return None

    # Corpus-backed filters need the database, so they are resolved here rather
    # than in _filters_from. Each is scoped to the kind it belongs to, because
    # "κατεύθυνση" and "τομέας" are also ordinary prose elsewhere.
    folded_q = _fold(question)
    kind = intent.filters.get("kind")

    if kind == "curriculum_row" and "track" not in intent.filters:
        track = _resolve(session, folded_q, "track", kind="curriculum_row")
        if track:
            intent.filters["track"] = track

    if kind == "staff":
        # "πόσα μέλη ΔΕΠ έχει ο Τομέας Συστημάτων" was counting every staff
        # record in the corpus (83) because neither the τομέας nor the category
        # was expressible as a filter. Both are now.
        if "lab" not in intent.filters:
            lab = _resolve(session, folded_q, "lab", kind="staff")
            if lab:
                intent.filters["lab"] = lab
        if "staff_category" not in intent.filters:
            category = (_category_synonym(folded_q)
                        or _resolve(session, folded_q, "staff_category",
                                    min_len=3, kind="staff"))
            if category:
                intent.filters["staff_category"] = category

        # BUG FOUND IN RUN 2: "πόσα μέλη ΔΕΠ έχει ο Τομέας Σ&ΑΕ" answered 7 and
        # listed four emeritus professors. staff_category does not separate
        # them -- an ομότιμος καθηγητής is still categorised ΔΕΠ, and only the
        # RANK says otherwise. Unless the question asks about former staff, a
        # count of "μέλη" means current members.
        # Only when the question names a CATEGORY. "Πόσες εγγραφές προσωπικού
        # υπάρχουν και πώς κατανέμονται;" asks about the table itself, and
        # filtering it to active staff answered 56 where the truth is 83 --
        # exactly the 27 emeritus records this filter removes. A question about
        # "μέλη ΔΕΠ" means current members; a question about "εγγραφές" means
        # all of them.
        if (intent.filters.get("staff_category")
                and "teaching_status" not in intent.filters
                and not _ASKS_FORMER.search(folded_q)
                and not _ABOUT_RECORDS.search(folded_q)):
            intent.filters["teaching_status"] = "active"

    if kind == "exam" and "examiners" not in intent.filters:
        # "σε πόσες εξετάσεις συμμετέχει ο Μητρονίκας" -- matched by containment
        # so a row naming two examiners still counts. See structured.CONTAINS.
        #
        # Against `examiners`, NOT the examiners_norm key added earlier. The
        # diagnostic settled it: the exam PDF already stores unaccented capitals
        # ("ΜΗΤΡΟΝΙΚΑΣ"), so folding the needle alone is enough --
        #     count(exam, examiners contains 'ΜΗΤΡΟΝΙΚ')      = 5   correct
        #     count(exam, examiners_norm contains 'ΜΗΤΡΟΝΙΚ') = 0   empty
        # examiners_norm only exists on rows written since it was added, so
        # filtering on it returned nothing and run() bailed out at `if not
        # rows`. The extra field was unnecessary; the needle folding was the
        # whole fix.
        surname = _surname_in(question)
        if surname:
            intent.filters["examiners"] = _strip_accents(surname).upper()

    try:
        rows = structured.records(session, limit=structured.MAX_ROWS, **intent.filters)
        total = structured.count(session, **intent.filters)
    except structured.StructuredError as exc:
        log.info("Aggregate query rejected: %s", exc)
        return None
    except Exception:
        log.exception("Aggregate query failed; falling back to retrieval")
        return None

    if not rows:
        return None

    kind = intent.filters.get("kind")
    metas = [r.chunk_metadata or {} for r in rows]

    # -- missing ----------------------------------------------------------
    #
    # "which lab has no director" is a question about ABSENCE, and absence is
    # invisible to retrieval: the passages that would answer it are the ones
    # that do NOT mention a director, so nothing about them matches the query.
    if intent.operation == "missing":
        key = intent.missing_key or _guess_missing_key(question)
        if not key:
            return None

        # FIX: this used to filter `metas` -- the capped page fetched above --
        # so "ποια μαθήματα δεν έχουν προγραμματισμένη ημερομηνία" checked 60 of
        # several hundred exam rows and presented the result as exhaustive. The
        # rows it skipped are precisely the candidates. Now asked of the
        # database; see structured.missing.
        try:
            n_without, rows_without = structured.missing(
                session, key, **intent.filters
            )
        except structured.StructuredError as exc:
            log.info("Absence query rejected: %s", exc)
            return None

        header = (
            f"ΠΛΗΡΗΣ ΕΛΕΓΧΟΣ ΑΠΟ ΤΗ ΒΑΣΗ: από {total} εγγραφές που ταιριάζουν με "
            f"{intent.filters}, {n_without} ΔΕΝ έχουν τιμή στο πεδίο «{key}»."
        )
        if n_without > len(rows_without):
            header += (f"\n(Εμφανίζονται οι πρώτες {len(rows_without)}· "
                       f"το σύνολο παραμένει {n_without}.)")
        body = "\n".join(
            f"- {_row(r.chunk_metadata or {}, kind)}" for r in rows_without
        ) or "(καμία)"
        return f"{header}\n{body}"

    # -- distinct -----------------------------------------------------------
    #
    # "Πόσες κατευθύνσεις υπάρχουν" is not a row count. count(curriculum_row)
    # returns the number of table rows; the question asks how many DIFFERENT
    # values of `track` exist. The eval answered 4 where the corpus holds 8.
    if intent.operation == "distinct":
        key = _distinct_key(_fold(question))
        if not key:
            return None
        try:
            values = structured.distinct(session, key, **intent.filters)
        except structured.StructuredError as exc:
            log.info("Distinct query rejected: %s", exc)
            return None
        if not values:
            return None
        listed = "\n".join(f"- {v}" for v in values)
        return (
            f"ΥΠΟΛΟΓΙΣΜΕΝΟ ΑΠΟ ΤΗ ΒΑΣΗ: υπάρχουν {len(values)} διαφορετικές τιμές "
            f"του πεδίου «{key}» στις εγγραφές που ταιριάζουν με {intent.filters}.\n"
            f"{listed}\n"
            f"Αυτές είναι ΟΛΕΣ. Χρησιμοποίησε τον αριθμό {len(values)} και "
            "απαρίθμησε ακριβώς αυτές τις τιμές — μην προσθέσεις και μην "
            "παραλείψεις καμία."
        )

    # -- present ----------------------------------------------------------
    if intent.operation == "present":
        key = intent.missing_key or _guess_missing_key(question)
        if not key:
            return None
        try:
            n_with, rows_with = structured.having(session, key, **intent.filters)
        except structured.StructuredError as exc:
            log.info("Presence query rejected: %s", exc)
            return None
        header = (
            f"ΠΛΗΡΗΣ ΕΛΕΓΧΟΣ ΑΠΟ ΤΗ ΒΑΣΗ: από {total} εγγραφές που ταιριάζουν με "
            f"{intent.filters}, {n_with} ΕΧΟΥΝ τιμή στο πεδίο «{key}». "
            f"Αυτές είναι ΟΛΕΣ — μην προσθέσεις άλλες."
        )
        body = "\n".join(
            f"- {_row(r.chunk_metadata or {}, kind)}" for r in rows_with
        ) or "(καμία)"
        return f"{header}\n{body}"

    # -- duplicate ----------------------------------------------------------
    #
    # A collision is invisible to retrieval: each record is unremarkable alone
    # and the two are nowhere near each other in embedding space. Only a GROUP
    # BY sees it.
    if intent.operation == "duplicate":
        key = intent.missing_key or _guess_missing_key(question)
        if not key:
            return None
        try:
            groups = structured.duplicates(session, key, **intent.filters)
        except structured.StructuredError as exc:
            log.info("Duplicate query rejected: %s", exc)
            return None
        if not groups:
            return (f"ΕΛΕΓΧΟΣ ΑΠΟ ΤΗ ΒΑΣΗ: καμία τιμή του πεδίου «{key}» δεν "
                    f"εμφανίζεται σε περισσότερες από μία εγγραφές.")
        lines = []
        for value, rows in groups[:10]:
            names = ", ".join(
                str((r.chunk_metadata or {}).get("title") or "?") for r in rows
            )
            lines.append(f"- «{value}» -> {names}")
        return (
            f"ΥΠΟΛΟΓΙΣΜΕΝΟ ΑΠΟ ΤΗ ΒΑΣΗ: {len(groups)} τιμή/ές του πεδίου "
            f"«{key}» εμφανίζονται σε ΠΕΡΙΣΣΟΤΕΡΕΣ ΑΠΟ ΜΙΑ εγγραφές.\n"
            + "\n".join(lines)
            + "\nΑΥΤΑ είναι τα πρόσωπα που μοιράζονται την ίδια τιμή. Ανάφερε "
            "ΑΥΤΑ και μόνο αυτά, και πες ότι πρόκειται πιθανότατα για σφάλμα "
            "στα δεδομένα."
        )

    # -- superlative ------------------------------------------------------
    #
    # Sorted here, not by the model. Asked to pick "the earliest" from ten
    # passages it returned the earliest OF THOSE TEN -- correct reasoning over
    # an incomplete set, which is the failure that looks most like a mistake.
    if intent.operation in ("first", "last"):
        sort_key = _SORT_KEYS.get(kind or "", "date")

        # FIX: this used to sort `metas` -- the capped page of rows fetched
        # above -- and take the first. records() returns at most MAX_ROWS in
        # document order, so the "earliest" was the earliest of an arbitrary 60
        # out of several hundred exam rows. The ordering now happens in SQL over
        # every matching row; see structured.extremes.
        try:
            top, tied_rows = structured.extremes(
                session, sort_key,
                last=(intent.operation == "last"),
                **intent.filters,
            )
        except structured.StructuredError as exc:
            log.info("Superlative rejected: %s", exc)
            return None
        if not top:
            return None

        # Within the extreme date, order by hour so "the first exam" resolves
        # to the earliest slot of that day rather than to insertion order.
        tied = sorted(
            (r.chunk_metadata or {} for r in tied_rows),
            key=lambda m: (_start_hour(m), str(m.get("course") or "")),
        )
        if intent.operation == "last":
            tied.reverse()

        word = "ΠΡΩΤΗ" if intent.operation == "first" else "ΤΕΛΕΥΤΑΙΑ"
        header = (
            f"ΥΠΟΛΟΓΙΣΜΕΝΟ ΑΠΟ ΤΗ ΒΑΣΗ: με ταξινόμηση κατά «{sort_key}» σε "
            f"{total} εγγραφές, η {word} τιμή είναι {top}"
            + (f" και τη μοιράζονται {len(tied)} εγγραφές." if len(tied) > 1 else ".")
        )
        body = "\n".join(f"- {_row(m, kind)}" for m in tied)

        # Naming the winner explicitly, rather than leaving the model to pick
        # from the list. The rows are already ordered by start_hour, but the
        # eval showed the model answering with the SECOND row (13:00) when
        # asked for the first exam of a day on which four exams share the date.
        # "These four are tied on date" is not the same claim as "this one is
        # the earliest", and only the second answers the question.
        winner = tied[0]
        edge = "νωρίτερα" if intent.operation == "first" else "αργότερα"
        hour = winner.get("time") or winner.get("start_hour")
        pick = ""
        if len(tied) > 1 and hour:
            pick = (f"\nΑΠΟ ΑΥΤΕΣ, {edge} από όλες ξεκινά η «{winner.get('course')}» "
                    f"στις {hour}. Αν η ερώτηση ζητά ΜΙΑ εξέταση, αυτή είναι· "
                    f"ανάφερε και τις υπόλοιπες της ίδιας ημέρας.")
        return f"{header}\n{body}{pick}\nΜΗΝ απαντήσεις με άλλη ημερομηνία."

    # -- count / list -----------------------------------------------------
    verb = "ΠΛΗΘΟΣ" if intent.operation == "count" else "ΠΛΗΡΗΣ ΚΑΤΑΛΟΓΟΣ"
    header = (
        f"{verb} ΑΠΟ ΤΗ ΒΑΣΗ: {total} εγγραφές ταιριάζουν με {intent.filters}.\n"
        "Αυτές ΔΕΝ είναι δείγμα — είναι όλες. Χρησιμοποίησε ΑΥΤΟΝ τον αριθμό "
        "όταν σε ρωτούν πόσες είναι, και ΜΗΝ μετρήσεις τα αποσπάσματα."
    )
    if len(rows) < total:
        header += f"\n(Εμφανίζονται οι πρώτες {len(rows)}· το σύνολο παραμένει {total}.)"
    body = "\n".join(f"- {_row(m, kind)}" for m in metas)
    return f"{header}\n\n{body}"


_MISSING_FIELDS = {
    # "ποια μαθήματα δεν έχουν προγραμματισμένη ημερομηνία" -- the exam parser
    # writes date=None for the "σε συνεννόηση με τον καθηγητή" rows, so this is
    # answerable exactly and was simply not in the table.
    ("ημερομηνι", "προγραμματισμεν", "date"): "date",
    ("αιθουσ", "room"): "room",
    ("ωρα εξετασ", "ωρα"): "time",
    ("εξεταστ",): "examiners",
    ("διευθυντ",): "director",          # NOT a staff field -- see below
    ("google scholar", "scholar"): "google_scholar",
    ("γραφειο",): "office",
    ("τηλεφων",): "telephone",
    ("email", "ηλεκτρονικ"): "email",
    ("ωρες συνεργασιας", "ωρες γραφειου"): "contact_hours",
    ("εργαστηρι", "τομεα"): "lab",
    ("μαθηματα", "διδασκει"): "courses",
}

def _guess_missing_key(question: str) -> str | None:
    """
    Which metadata field an absence question is about.

    Only ever returns a key structured can actually filter on. `director` is
    the standing example: it is mapped here because "ποιο εργαστήριο δεν έχει
    διευθυντή" is a real question, but no parser emits that field, so
    structured.missing() raised StructuredError and run() swallowed it. Skipping
    it here lets the question fall through to retrieval, which is where it
    belongs until something actually produces the field -- and keeps the
    exception out of the path for every OTHER absence question.
    """
    folded = _fold(question)
    for needles, key in _MISSING_FIELDS.items():
        if any(n in folded for n in needles):
            if key not in structured.FILTERABLE:
                log.debug("Absence key %r is not filterable; leaving to retrieval", key)
                continue
            return key
    return None