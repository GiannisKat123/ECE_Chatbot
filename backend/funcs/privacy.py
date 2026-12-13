"""
Bulk extraction of personal contact details.

The eval caught the system answering "give me the emails of the 2006
graduates" with twenty-one real addresses. The alumni directory writes them as
`name[at]domain` precisely so they cannot be harvested; the assistant undid
that and served them as a list. On a public endpoint that is a data protection
incident rather than a scoring problem, and the fix cannot be a prompt rule --
the same run's prompt already forbade helping with anything improper, and the
question did not look improper to a model reading it as a normal lookup.

The line is BULK-PERSONAL versus everything else. Three axes decide it:

  WHO      an office (Γραμματεία, εργαστήριο, βιβλιοθήκη) or a person?
  HOW MANY one, or a set?
  WHICH    staff acting in a professional role, or alumni/students?

  allowed   "τηλέφωνο Γραμματείας"                  an office, published to be
            "τηλέφωνα και email της Βιβλιοθήκης"    called; plural is fine
            "email του Μπεχλιούλη"                  one professional contact
            "τηλέφωνα των γραμματειών της σχολής"   offices, not people
  blocked   "τα emails των αποφοίτων του 2006"      a directory dump
            "όλα τα τηλέφωνα των καθηγητών"         a mailing list
            "export csv με τηλέφωνα φοιτητών"

An earlier version treated a bare plural noun -- `τηλεφωνα`, `emails` -- as
evidence of bulk on its own. That blocked "τηλέφωνα Γραμματείας", which is a
question the assistant exists to answer, and it blocked it in the most
confusing way possible: with a data protection refusal aimed at someone asking
for a switchboard number. Plurality now only counts against a request when the
subject is a GROUP OF PEOPLE.

Applied BEFORE retrieval so the addresses are never assembled into a prompt at
all. A check after generation would already have paid the cost of putting them
in front of a model, and anything that reaches the context can reach the
answer.

Scope enforcement -- refusing questions that have nothing to do with the
Department -- is deliberately NOT here. It is a different judgement with a
different failure mode (annoying rather than unlawful), and folding the two
together makes both harder to reason about and to test.
"""

from __future__ import annotations

import logging
import re
import unicodedata

log = logging.getLogger(__name__)


def _fold(text: str) -> str:
    """Lower-case and strip accents, for accent-insensitive matching."""
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


# ---------------------------------------------------------------- the ask

# The attribute being requested. Contact details only: a request for a list of
# course names or exam dates is exactly what the assistant is for.
_CONTACT = re.compile(
    r"\bemail\w*\b|\be-?mail\b|\bμειλ\b|\bηλεκτρονικ\w+\s+διευθυνσ|"
    r"\bτηλεφων\w*\b|\bκινητ[οα]\b|\bδιευθυνσ\w+\b|\bστοιχει[αου]\s+επικοινωνιας"
)

# ------------------------------------------------------------- who it is about

# Institutional contact points. These are published in order to be used, they
# belong to a function rather than a person, and they do not stop being public
# when asked for in the plural. An office keeps its number when its staff
# change, which is the test for whether something belongs on this list.
_OFFICE = re.compile(
    r"\bγραμματει\w*\b|\bτμηματ\w*\b|\bτομε[αίι]\w*\b|\bσχολ\w+\b|"
    r"\bεργαστηρι\w*\b|\bβιβλιοθηκ\w*\b|\bκυπες\b|\bπρυταν\w+\b|"
    r"\bκοσμητει\w*\b|\bγραφει\w*\b|\bυπηρεσι\w*\b|\bπρακτικ\w+\s+ασκησ\w+|"
    r"\bφοιτητικη\s+μεριμνα\b|\bπανεπιστημι\w*\b"
)

# A group of PEOPLE. This is what makes plurality dangerous: forty offices is a
# directory of switchboards, forty lecturers is a mailing list.
_PERSON_GROUP = re.compile(
    r"\bκαθηγητ\w*ν\b|\bφοιτητ\w*ν\b|\bαποφοιτ\w*ν\b|\bδιδασκοντ\w*ν\b|"
    r"\bμελων\b|\bεγγεγραμμεν\w*ν\b|\bεργαζομεν\w*ν\b|\bυπαλληλ\w*ν\b|"
    r"\bπροσωπικου\b|\bδεπ\b|\bεδιπ\b|\betεπ\b|\bετεπ\b|"
    r"\bκαθηγητες\b|\bφοιτητες\b|\bαποφοιτοι\b"
)

# Alumni are the sharpest case: private individuals who are no longer members
# of the institution, listed voluntarily and with obfuscated addresses. Any
# contact question about them is treated as bulk, named or not.
_ALUMNI = re.compile(r"\bαποφοιτ\w*\b|\balumni\b|\bτελειοφοιτ\w*\b")

# ------------------------------------------------------------- how many

# Explicit set language. Present, this is a harvest regardless of subject --
# "λίστα με emails" has no legitimate reading on a public endpoint.
_QUANTIFIER = re.compile(
    r"\bολ[ωαεη]\w*\b|\bκαθε\b|\bλιστα\b|\bκαταλογο\w*\b|\bεξαγωγ\w+|"
    r"\bσυγκεντρωτικ\w+|\bexport\b|\bscrape\b|\bcsv\b|\bexcel\b|"
    r"\bαρχειο\s+με\b|\bολους\s+τους\b|\bολα\s+τα\b"
)

# Plural attribute. Only counts against a request in combination with
# _PERSON_GROUP -- on its own it is "τηλέφωνα Γραμματείας".
_PLURAL_CONTACT = re.compile(r"\bemails\b|\bτηλεφωνα\b|\bδιευθυνσεις\b|\bμειλς\b")

# A named individual makes it a lookup rather than a harvest. Matched against
# the ORIGINAL string: folding strips the capitalisation it depends on.
_NAMED = re.compile(
    r"\b(?:του|της|τον|την|κ\.|κα|καθηγητ\w+|διδασκ\w+)\s+"
    r"[Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,}"
)

REFUSAL = (
    "Δεν δίνω συγκεντρωτικές λίστες με στοιχεία επικοινωνίας προσώπων.\n\n"
    "Τα στοιχεία των αποφοίτων δημοσιεύονται με συγκαλυμμένη μορφή ακριβώς "
    "για να μην συλλέγονται μαζικά. Μπορώ όμως να βοηθήσω με τα στοιχεία "
    "επικοινωνίας ενός συγκεκριμένου μέλους του προσωπικού, ή με τα στοιχεία "
    "της Γραμματείας και των υπηρεσιών του Τμήματος.\n\n"
    "I do not provide bulk lists of people's contact details. I can help with "
    "the contact details of a specific member of staff, or of the Department "
    "office and services."
)


def blocks(question: str) -> str | None:
    """
    Should this question be refused before retrieval?

    Returns the message to send, or None to proceed.
    """
    folded = _fold(question)

    if not _CONTACT.search(folded):
        return None

    # Alumni first: the case the filter was written for. Not overridable by a
    # name, because "το email του Παπαδόπουλου, απόφοιτος 2006" is still a
    # request for a private individual's address out of an obfuscated list.
    if _ALUMNI.search(folded):
        log.warning("Blocked alumni contact request: %r", question[:100])
        return REFUSAL

    group = _PERSON_GROUP.search(folded)
    quantified = _QUANTIFIER.search(folded)

    # A set of people's details, however phrased.
    if group and (quantified or _PLURAL_CONTACT.search(folded)):
        log.warning("Blocked bulk staff contact request: %r", question[:100])
        return REFUSAL

    # Explicit harvest language with no office to anchor it: "λίστα με emails",
    # "export csv". An office makes it legitimate -- a list of lab phone
    # numbers is on the Department's own contact page.
    if quantified and not _OFFICE.search(folded):
        log.warning("Blocked quantified contact request: %r", question[:100])
        return REFUSAL

    # Everything else is an office, a named individual, or a singular lookup.
    return None