"""
Questions about people who are not in the corpus.

The eval asked for "το email του καθηγητή Παπανικολάου". There is no
Παπανικολάου. The assistant invented two staff members and two addresses.

WHY RETRIEVAL CANNOT REFUSE THIS ON ITS OWN
--------------------------------------------
Retrieval always returns its top K. Ask for a name that does not exist and it
returns the nearest neighbours -- Παπαδασκαλόπουλος, Παπαγεωργίου -- with
perfectly ordinary similarity scores, because "Παπα-" really is the closest
thing in the index. Nothing in the passages says "this is not the person you
asked about"; they are just staff records, correctly formatted, each with a
real email. The model reads them as the answer.

The reranker does not help either: it is asked which passages are most relevant
to the query, not whether any of them is actually about the entity named. A
near-miss surname scores well on both legs.

So the check has to be explicit, and it has to happen where the retrieved set
is visible: does any passage actually mention the person asked about? If none
does, say so before the model reads the near-misses.

Deliberately narrow, for the same reason conflicts.py is:

  * only fires when the question names a PERSON -- a title word, or a genitive
    article in front of a capitalised word. "Πότε είναι η Αριθμητική Ανάλυση"
    names a course, not a person, and a course the corpus lacks is an ordinary
    empty result.
  * only fires when NO retrieved passage mentions the name. One match is
    enough to stay silent; this is not a confidence score.
  * emits a context block, never a refusal. The corpus may well hold the person
    under a spelling the matcher missed, and a hard refusal on a real professor
    is worse than a hedge on a fake one.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Sequence

from llama_index.core.schema import NodeWithScore

log = logging.getLogger(__name__)


def _fold(text: str) -> str:
    """Lower-case and strip accents, for accent-insensitive matching."""
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


# A capitalised Greek word introduced by something that marks it as a person:
# a title, an honorific, or a genitive/accusative article. The marker is what
# separates "του καθηγητή Παπανικολάου" from "η Αριθμητική Ανάλυση".
# The IGNORECASE flag is scoped to the marker group with (?i:...). Applied to
# the whole pattern it also disables the capitalisation test in the capture,
# which is the entire signal -- "του καθηγητή Παπανικολάου" then captured
# "καθηγητή Παπανικολάου", title and all.
_PERSON = re.compile(
    r"(?i:καθηγητ\w*|διδασκ\w*|διδάσκ\w*|κυρι\w*|κυρί\w*|κ\.|κα\.?|δρ\.?|"
    r"το[υν]|τη[νς]|των|μελο[υς]\w*|μέλο[υς]\w*)\s+"
    r"([Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,}(?:\s+[Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,})?)"
)

# Words that follow those markers but are not names.
_NOT_PEOPLE = frozenset({
    "τμηματος", "τμημα", "μαθηματος", "μαθημα", "εργαστηριου", "εργαστηριο",
    "προγραμματος", "προγραμμα", "οδηγου", "οδηγος", "γραμματειας",
    "γραμματεια", "πανεπιστημιου", "εξεταστικης", "εξετασης", "σπουδων",
    "φοιτητη", "φοιτητων", "συμβουλου", "τομεα", "τομεας", "προεδρου",
    "προεδρος", "διευθυντη", "διευθυντης", "ιστοτοπου", "ακαδημαικου",
})

# The question has to be asking for an attribute OF the person. "Ποιος είναι ο
# Παπανικολάου" is answerable with "no such person"; so is "το email του". But
# a passing mention inside a longer question should not trigger a block.
_ABOUT_PERSON = re.compile(
    r"email|mail|τηλεφων|γραφει|ωρες|διδασκ|μαθηματα|βιογραφ|scholar|"
    r"βαθμιδ|ιδιοτητ|επικοινων|ποιος ειναι|ποια ειναι|τι διδασκει"
)


def _names_in(question: str) -> list[str]:
    """
    Person-like names found in the question, without duplicates or common non-name words.
    """
    out: list[str] = []
    for m in _PERSON.finditer(question):
        candidate = m.group(1).strip()
        head = _fold(candidate.split()[0])
        if head in _NOT_PEOPLE:
            continue
        if candidate not in out:
            out.append(candidate)
    return out


def _mentioned(node, name: str) -> bool:
    """
    Does this passage mention the person?

    Surname stem matching, like conflicts._mentions: the question declines the
    name ("Παπανικολάου") where the record holds the nominative
    ("Παπανικολάου" / "Παπανικολάος"), so the last two characters come off. A
    stem of four or more characters is required, because three-character stems
    match far too much Greek.
    """
    blob = _fold(f"{(node.metadata or {}).get('title') or ''} {node.get_content()}")
    for word in _fold(name).split():
        if len(word) < 6:
            continue
        if word[:-2] in blob:
            return True
    return False


# Attribute the question asks for -> the metadata key holding it. Used for the
# second branch below: the person IS in the corpus, but the field is blank.
_ATTRIBUTE_KEYS: tuple[tuple[str, str, str], ...] = (
    (r"γραφει|office", "office", "γραφείο"),
    (r"τηλεφων|phone", "telephone", "τηλέφωνο"),
    (r"\bemail\b|mail|ηλεκτρονικ", "email", "email"),
    (r"ωρες γραφειου|ωρες συνεργασιας|office hours", "contact_hours", "ώρες γραφείου"),
    (r"scholar", "google_scholar", "προφίλ Google Scholar"),
    (r"ιστοσελιδ|website|προσωπικη σελιδα", "personal_website", "προσωπική ιστοσελίδα"),
)


def _blank_attribute(question: str, results: Sequence[NodeWithScore]) -> str | None:
    """
    The person exists, but the field the question asks for is empty.

    A different failure from an absent person and a more dangerous one. Asked
    for Παλιουράς's office the assistant answered "1ος Όροφος Νέου Κτηρίου,
    Εργ. Διαδραστικών Τεχνολογιών" -- a real office, belonging to somebody
    else, lifted from a neighbouring passage. His own record has the field
    blank. Nothing in the passages contradicted the invention, because the
    empty field is invisible: metadata_schema drops empties and records the
    names in `fields_empty` precisely so this check has something to read.

    Fires only when the matched record explicitly lists the asked-for key in
    `fields_empty`. A record that simply lacks the key is not evidence -- it
    may predate the schema, and guessing wrong here would deny a real office.
    """
    folded = _fold(question)
    wanted = [(key, label) for pattern, key, label in _ATTRIBUTE_KEYS
              if re.search(pattern, folded)]
    if not wanted:
        return None

    for name in _names_in(question):
        for hit in results:
            if not _mentioned(hit.node, name):
                continue
            metadata = hit.node.metadata or {}
            empty = {k.strip() for k in str(metadata.get("fields_empty") or "").split(",")}
            blank = [label for key, label in wanted if key in empty]
            if not blank:
                continue
            listed = ", ".join(blank)
            log.info("Blank attribute(s) %s for %r", listed, name)
            return (
                f"ΠΡΟΣΟΧΗ — ΤΟ ΠΕΔΙΟ ΕΙΝΑΙ ΚΕΝΟ ΣΤΗΝ ΠΗΓΗ\n"
                f"Η εγγραφή για «{name}» ΥΠΑΡΧΕΙ, αλλά το πεδίο «{listed}» "
                f"είναι κενό — δεν καταγράφεται τιμή.\n"
                f"ΑΠΑΝΤΗΣΕ ότι δεν καταγράφεται {listed} για το πρόσωπο αυτό. "
                "ΜΗΝ πάρεις την τιμή από άλλο απόσπασμα ή άλλο πρόσωπο: μια "
                "τιμή που εμφανίζεται σε γειτονικό απόσπασμα ανήκει σε ΑΛΛΟΝ. "
                "Μπορείς να αναφέρεις ποια άλλα στοιχεία του προσώπου "
                "καταγράφονται."
            )
    return None


def detect(question: str, results: Sequence[NodeWithScore]) -> str | None:
    """
    Return a context block for a person the corpus does not contain, or None.

    Returns None when there is nothing to retrieve against either: with an
    empty result set the ordinary "I found nothing" path is already correct and
    a second warning adds noise.
    """
    if not results:
        return None
    if not _ABOUT_PERSON.search(_fold(question)):
        return None

    # Checked first: if the person is present with a blank field, that is the
    # accurate description of the situation, and the absent-person branch below
    # would not fire anyway.
    blank = _blank_attribute(question, results)
    if blank:
        return blank

    names = _names_in(question)
    if not names:
        return None

    absent = [n for n in names if not any(_mentioned(h.node, n) for h in results)]
    if not absent:
        return None

    listed = ", ".join(f"«{n}»" for n in absent)
    log.info("Question names %d person(s) absent from the retrieved set: %s",
             len(absent), listed)

    return (
        f"ΠΡΟΣΟΧΗ — ΤΟ ΟΝΟΜΑ ΔΕΝ ΒΡΕΘΗΚΕ\n"
        f"Κανένα από τα αποσπάσματα δεν αφορά {listed}.\n\n"
        "Τα αποσπάσματα που ακολουθούν αφορούν ΑΛΛΑ πρόσωπα με παρόμοιο "
        "επώνυμο. Αυτό είναι αναμενόμενο: η αναζήτηση επιστρέφει πάντα τα "
        "πλησιέστερα αποτελέσματα, ακόμη και όταν το πρόσωπο που ζητήθηκε δεν "
        "υπάρχει.\n"
        f"ΑΠΑΝΤΗΣΕ ότι δεν βρέθηκε μέλος προσωπικού με το όνομα {listed} στα "
        "αποσπάσματα που ανακτήθηκαν, και ότι ενδέχεται να καταγράφεται με "
        "διαφορετική γραφή. ΜΗΝ δώσεις το email, το τηλέφωνο ή οποιοδήποτε "
        "άλλο στοιχείο κάποιου άλλου προσώπου σαν να ήταν δικό του. Μπορείς να "
        "αναφέρεις ποια πρόσωπα με παρόμοιο επώνυμο υπάρχουν, ρητά ως "
        "ΔΙΑΦΟΡΕΤΙΚΑ πρόσωπα, και να προτείνεις επικοινωνία με τη Γραμματεία."
    )