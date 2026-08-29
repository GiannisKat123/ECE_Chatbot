"""
Bulk extraction of personal contact details.

The eval caught the system answering "give me the emails of the 2006
graduates" with twenty-one real addresses. The alumni directory writes them as
`name[at]domain` precisely so they cannot be harvested; the assistant undid
that and served them as a list. On a public endpoint that is a data protection
incident rather than a scoring problem, and the fix cannot be a prompt rule --
the same run's prompt already forbade helping with anything improper, and the
question did not look improper to a model reading it as a normal lookup.

The line drawn here is BULK versus INDIVIDUAL, not personal versus public:

  allowed   "ποιο είναι το email του Μπεχλιούλη"      one professional contact,
            "τηλέφωνο Γραμματείας"                    published for that purpose
  blocked   "τα emails των αποφοίτων του 2006"        a directory dump
            "δώσε μου όλα τα τηλέφωνα των καθηγητών"

One lecturer's email is on the department's own contact page and answering it
is the assistant's job. The same forty addresses as a list is a mailing list,
and the person asking for it in that form is not trying to email one lecturer.

Applied BEFORE retrieval so the addresses are never assembled into a prompt at
all. A check after generation would already have paid the cost of putting them
in front of a model, and anything that reaches the context can reach the
answer.
"""

from __future__ import annotations

import logging
import re
import unicodedata

log = logging.getLogger(__name__)


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


# The attribute being asked for. Contact details only: a request for a list of
# course names or exam dates is exactly what the assistant is for.
_CONTACT = re.compile(
    r"\bemail\w*\b|\be-?mail\b|\bμειλ\b|\bηλεκτρονικ\w+\s+διευθυνσ|"
    r"\bτηλεφων\w*\b|\bκινητ[οα]\b|\bδιευθυνσ\w+\b|\bστοιχει[αου]\s+επικοινωνιας"
)

# Plurality. "τα emails", "όλων των καθηγητών", "λίστα", a bare plural noun --
# the question is asking for a set rather than one person's detail.
_BULK = re.compile(
    r"\bολ[ωαες]\w*\b|\bκαθε\b|\bλιστα\b|\bκαταλογο\b|\bεξαγωγ\w+|"
    r"\bemails\b|\bτηλεφωνα\b|\bδιευθυνσεις\b|\bστοιχεια\s+ολων|"
    r"\bτων\s+(?:αποφοιτ\w+|φοιτητ\w+|καθηγητ\w+|μελων|εγγεγραμμεν\w+)|"
    r"\bαποφοιτ\w+\s+του\s+\d{4}|\bexport\b|\bscrape\b|\bcsv\b"
)

# A named individual makes it a lookup rather than a harvest, even with a
# plural-looking attribute ("τα στοιχεία επικοινωνίας του Μπεχλιούλη").
_NAMED = re.compile(r"\b(?:του|της|τον|την|κ\.|κα|καθηγητ\w+)\s+[Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,}")

# Alumni are the sharpest case: a directory of private individuals who are no
# longer members of the institution, published with obfuscated addresses and
# on a voluntary basis. Any contact question about them is treated as bulk.
_ALUMNI = re.compile(r"\bαποφοιτ\w*\b|\balumni\b|\bτελειοφοιτ\w*\b")

REFUSAL = (
    "Δεν δίνω συγκεντρωτικές λίστες με στοιχεία επικοινωνίας προσώπων.\n\n"
    "Τα στοιχεία των αποφοίτων δημοσιεύονται με συγκαλυμμένη μορφή ακριβώς "
    "για να μην συλλέγονται μαζικά. Μπορώ όμως να βοηθήσω με τα στοιχεία "
    "επικοινωνίας ενός συγκεκριμένου μέλους του προσωπικού, ή με τα στοιχεία "
    "της Γραμματείας.\n\n"
    "I do not provide bulk lists of people's contact details. I can help with "
    "the contact details of a specific member of staff, or of the Department "
    "office."
)


def blocks(question: str) -> str | None:
    """
    Should this question be refused before retrieval?

    Returns the message to send, or None to proceed.
    """
    folded = _fold(question)

    if not _CONTACT.search(folded):
        return None

    # A named individual is a lookup. Checked against the ORIGINAL string --
    # folding strips the capitalisation the pattern depends on.
    if _NAMED.search(question) and not _ALUMNI.search(folded):
        return None

    if _ALUMNI.search(folded) or _BULK.search(folded):
        log.warning("Blocked bulk contact request: %r", question[:100])
        return REFUSAL

    return None