"""
Cross-document disagreement.

The corpus describes the same people and courses in more than one place, and
the places disagree. Observed:

    Κουλουρίδης   guide p.131  2610 996 896 / koulouridis@ece.upatras.gr
                  staff.json   +302610996168 / stavros.koulouridis@upatras.gr
    Κωνσταντινοπούλου  guide  2610 996 420      website  2610 996418
    Ηλεκτρικές Εγκαταστάσεις  guide "Εντεταλμένος Διδάσκων"
                              exam schedule  "Παπαγεωργίου"

Both passages are retrieved. The model reports one and never mentions the
other, so the reader has no way to know a second value exists. The answer
prompt says "if two passages disagree, say so" twice and it does not fire --
the instruction asks the model to notice something it has no reason to look
for, across passages it is reading for a different purpose.

WHY THIS IS NOT A FIELD COMPARISON
-----------------------------------
The obvious implementation -- take the retrieved passages, group by `title`,
compare `telephone` -- finds nothing on this corpus. staff.json produces one
record per person with a `telephone` field; the study guide produces ONE chunk
titled "Μέλη Δ.Ε.Π." covering pages 7-10 with every lecturer as prose and no
per-person fields at all. There is nothing to compare against.

So this detects the CONDITION for a conflict rather than the conflict itself:
the question asks for an attribute of a named entity, and that entity is
described by passages from two different documents. It then tells the model to
read both and report any difference. That is a check the model can perform --
it has both passages in front of it -- where "notice disagreements in general"
was not.

False positives are cheap: two sources that agree produce a sentence saying
they agree, which is also useful.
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


# Attributes whose value a reader will act on -- ring the number, send the
# email, turn up at the office. A wrong one wastes their afternoon, which is
# why these and not, say, a research interest.
_ATTRIBUTE_WORDS = {
    "telephone": ("τηλεφων", "τηλ.", "phone"),
    "email": ("email", "mail", "ηλεκτρονικ"),
    "office": ("γραφειο", "office"),
    "contact_hours": ("ωρες γραφειου", "ωρες συνεργασιας", "office hours"),
    "teachers": ("διδασκ", "αναθεση", "υπευθυν", "teaches"),
    # Added: every one of these produced a wrong single-value answer in the eval
    # where two sources disagreed. google_scholar in particular is the field
    # where two staff records share one id.
    "google_scholar": ("scholar", "google scholar"),
    "lab": ("εργαστηρι", "διευθυντ", "τομεα", "laboratory"),
    "staff_rank": ("βαθμιδα", "ιδιοτητα", "rank"),
}

# Deliberately NOT here: date, room, examiners, ECTS.
#
# Those appear in the guide AND the exam schedule, but the two are
# COMPLEMENTARY rather than competing -- the guide describes the course, the
# schedule says when it is sat. Firing on them turned thirteen currently
# correct answers into candidates for unnecessary hedging, because the model
# was asked to reconcile two passages that were never in disagreement.
#
# What remains is the set where two documents genuinely claim the same fact:
# a person's contact details (staff.json vs the guide's Μέλη Δ.Ε.Π. table vs
# the website) and who teaches a course (the guide's assignment vs the
# examiner named in the schedule).


def _asked_attributes(question: str) -> list[str]:
    """
    Attributes the question asks about (keys of ``_ATTRIBUTE_WORDS`` whose words appear in it).
    """
    folded = _fold(question)
    return [key for key, needles in _ATTRIBUTE_WORDS.items()
            if any(n in folded for n in needles)]


# A capitalised Greek word of four or more letters. Good enough to spot
# "Κουλουρίδης" or "Ηλεκτρικές Εγκαταστάσεις" without a NER model, and a miss
# simply means no block is emitted.
#
# FIX: this carried a `(?<!^)` guard meant to skip a sentence-initial capital.
# Questions are one line, so it discarded any name the question OPENS with --
# "Κουλουρίδης τι τηλέφωνο έχει;", "Μπεχλιούλης ποιο email;" -- which is a
# common way to ask. The guard is dropped and the cost of the occasional
# ordinary sentence-initial word is one extra candidate that then fails the
# two-source test below.
_PROPER = re.compile(r"\b([Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,}(?:\s+[Α-ΩΆΈΉΊΌΎΏ][α-ωά-ώ]{3,})*)")

# Words that look like names to the pattern above but never are. Without this
# the leading "Ποιος"/"Ποιο" of most questions becomes a candidate entity.
_NOT_NAMES = frozenset({
    "ποιος", "ποια", "ποιο", "ποιες", "ποιοι", "ποσο", "ποσα", "ποσες",
    "πωσ", "πως", "που", "ποτε", "γιατι", "τηλεφωνο", "email", "γραφειο",
    "ωρες", "μπορω", "θελω", "ειναι", "εχει", "υπαρχει", "δωσε",
})


def _named_entities(question: str) -> list[str]:
    """Capitalised names found in the question, minus common words that are not names."""
    out = []
    for m in _PROPER.finditer(question):
        entity = m.group(1).strip()
        if _fold(entity) in _NOT_NAMES:
            continue
        out.append(entity)
    return out


def _mentions(node, entity: str) -> bool:
    """
    Does this passage describe the entity?

    Checks the text as well as the title, because the guide's version of a
    person is a name inside a four-page table rather than a titled record.
    Surname-only matching: Greek declension means the question says
    "Κουλουρίδη" where the document says "Κουλουρίδης", so a whole-word
    comparison misses. The stem is what survives both.
    """
    blob = _fold(f"{(node.metadata or {}).get('title') or ''} {node.get_content()}")
    for word in _fold(entity).split():
        if len(word) < 5:
            continue
        # Drop the last two characters to survive -ης/-η/-ου/-ας endings.
        if word[:-2] in blob:
            return True
    return False


def detect(question: str, results: Sequence[NodeWithScore]) -> str | None:
    """
    Return a context block warning of possible disagreement, or None.

    Fires when the question asks for a specific attribute of a named entity and
    EITHER that entity appears in passages from two or more different documents,
    OR the retrieved passages carry more than one distinct value for the asked
    attribute. The second condition is the one that catches same-file scrape
    errors, where both records come from staff.json and one of them holds
    somebody else's phone number.

    The attribute requirement stays: without it the question is general and a
    comparison adds noise.
    """
    attributes = _asked_attributes(question)
    if not attributes:
        return None

    entities = _named_entities(question)
    if not entities:
        return None

    for entity in entities:
        by_document: dict[str, list[int]] = {}
        # Distinct values the passages actually carry for each asked attribute.
        # FIX: the old test was "two or more documents mention this entity",
        # which misses the case that matters most -- two records from the SAME
        # file disagreeing, which is exactly the shape of the scrape errors in
        # this corpus (Καζάκος carrying Δασκαλάκη's email, Μπεχλιούλης and
        # Σκούρας sharing a Scholar id). It also missed the reverse case, where
        # both sources were retrieved but one had no `document_name`.
        values: dict[str, dict[str, list[int]]] = {a: {} for a in attributes}

        for i, hit in enumerate(results, start=1):
            if not _mentions(hit.node, entity):
                continue
            metadata = hit.node.metadata or {}
            document = metadata.get("document_name") or "?"
            by_document.setdefault(document, []).append(i)
            for attribute in attributes:
                raw = str(metadata.get(attribute) or "").strip()
                if raw:
                    values[attribute].setdefault(_fold(raw), []).append(i)

        disagreeing = [a for a, seen in values.items() if len(seen) > 1]

        if len(by_document) < 2 and not disagreeing:
            continue

        where = "; ".join(
            f"{doc} (απόσπασμα {', '.join(f'[{n}]' for n in nums)})"
            for doc, nums in by_document.items()
        )
        labels = {
            "telephone": "τηλέφωνο", "email": "email", "office": "γραφείο",
            "contact_hours": "ώρες γραφείου", "teachers": "διδάσκων",
            "examiners": "εξεταστής", "date": "ημερομηνία",
            "room": "αίθουσα", "ects": "ECTS",
        }
        asked = ", ".join(labels.get(a, a) for a in attributes)

        log.info(
            "Possible conflict on %r across %d documents; differing fields: %s",
            entity, len(by_document), ", ".join(disagreeing) or "none",
        )

        # When the passages carry outright different values, say so explicitly
        # rather than asking the model to go and look. This is the strongest
        # signal available and it was being thrown away.
        conflict_lines = ""
        if disagreeing:
            parts = []
            for attribute in disagreeing:
                shown = "; ".join(
                    f"«{value}» (απόσπασμα {', '.join(f'[{n}]' for n in nums)})"
                    for value, nums in values[attribute].items()
                )
                parts.append(f"- {labels.get(attribute, attribute)}: {shown}")
            conflict_lines = (
                "ΔΙΑΠΙΣΤΩΜΕΝΗ ΔΙΑΦΟΡΑ ΤΙΜΩΝ στα αποσπάσματα:\n"
                + "\n".join(parts)
                + "\n\n"
            )

        # Wording follows the actual situation: two documents, or two records
        # inside one. Claiming "more than one document" for a same-file clash
        # would be a small lie in a block whose whole job is accuracy.
        origin = (
            f"Το «{entity}» εμφανίζεται σε ΠΕΡΙΣΣΟΤΕΡΑ ΑΠΟ ΕΝΑ έγγραφα: {where}."
            if len(by_document) >= 2 else
            f"Το «{entity}» εμφανίζεται σε ΠΕΡΙΣΣΟΤΕΡΕΣ ΑΠΟ ΜΙΑ εγγραφές: {where}."
        )

        return (
            f"ΠΡΟΣΟΧΗ — ΑΣΥΜΦΩΝΕΣ ΠΗΓΕΣ ΓΙΑ ΤΟ ΙΔΙΟ ΘΕΜΑ\n"
            f"{origin}\n"
            f"Η ερώτηση ζητά: {asked}.\n\n"
            f"{conflict_lines}"
            "ΠΡΙΝ ΑΠΑΝΤΗΣΕΙΣ: διάβασε ΚΑΘΕ ένα από αυτά τα αποσπάσματα και βρες "
            "την τιμή που δίνει το καθένα.\n"
            "- Αν συμφωνούν, δώσε την τιμή κανονικά.\n"
            "- Αν ΔΙΑΦΕΡΟΥΝ, δώσε ΚΑΙ ΤΙΣ ΔΥΟ, πες ποιο έγγραφο δίνει ποια, και "
            "πρότεινε επιβεβαίωση από τη Γραμματεία. ΜΗΝ διαλέξεις σιωπηλά μία "
            "από τις δύο: ο φοιτητής που θα καλέσει λάθος αριθμό δεν έχει τρόπο "
            "να ξέρει ότι υπήρχε και δεύτερος.\n"
            "- Τα δεδομένα του Τμήματος περιέχουν γνωστά λάθη άντλησης (π.χ. το "
            "email ενός προσώπου αποδίδεται σε άλλο). Αν μια τιμή φαίνεται να "
            "ανήκει σε διαφορετικό πρόσωπο από αυτό που ρωτήθηκε, πες το."
        )

    return None