"""
Cross-alphabet identifier folding.

The ONLY piece of custom retrieval logic kept after the move to llama-index.

Why it has to exist: a course code typed with Greek capitals (ECE_ΑΚ705) and
the same code typed with Latin ones (ECE_AK705) are different strings at the
codepoint level. Α/A, Κ/K, Ρ/P and friends are visually identical and
semantically the same character to a human, and different to every tokenizer
in existence. Postgres's `greek` text search config stems Greek words; it does
not transliterate. Dense embeddings treat rare identifiers as noise. So
nothing in the stack solves this for us.

The fix is preprocessing, not retrieval: fold the identifier to one canonical
form BOTH when indexing a chunk and when handling a query. After that, plain
BM25 inside Postgres matches them, and no custom retriever is required.

Applied in exactly two places:
  * indexing.build_nodes()  -- before the text is embedded and indexed
  * indexing.retrieve()     -- before the query reaches the retriever
"""

from __future__ import annotations

import re

# Greek capitals that are visually identical to a Latin capital. Deliberately
# only the unambiguous ones -- Γ, Δ, Λ, Ξ, Π, Σ, Φ, Ψ, Ω have no Latin twin
# and must be left alone.
GREEK_TO_LATIN = str.maketrans("ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ", "ABEZHIKMNOPTYX")

# ECE_ΑΚ705, ECE_Y101, ECE_ΓΕ203 ... letters may come from either alphabet.
# FIX: `\d{3,4}` excluded the two-digit Imperial codes (ECE_IMP01/02/03), so
# they were never folded and never recognised as identifiers. See the note in
# doc_parsing/study_guide.py -- the same off-by-one lived in five files.
COURSE_CODE = re.compile(r"\bECE[_\-]?[A-ZΑ-Ω]{0,4}\d{2,4}\b", re.IGNORECASE)


# Room labels have the same confusable problem as course codes and the same
# fix. ΗΛ4 typed with a Latin H is a different string and an identical room;
# folding both sides sends them to one spelling. Λ has no Latin twin, so the
# canonical form is the mixed HΛ4 -- ugly to read, identical on both sides,
# which is all that matters for an exact-match leg.
ROOM_CODE = re.compile(r"\b(?:[ΗH][ΛL]|HL)\s?\d{1,2}\b", re.IGNORECASE)


def _canonical(match: re.Match) -> str:
    return match.group(0).upper().translate(GREEK_TO_LATIN).replace("-", "_")


def _canonical_room(match: re.Match) -> str:
    return match.group(0).upper().translate(GREEK_TO_LATIN).replace(" ", "")


def fold(text: str) -> str:
    """
    Rewrite every course code in `text` to its canonical Latin-uppercase form.

    Everything that is not a course code is untouched, so Greek prose survives
    intact for the Greek stemmer to handle.
    """
    if not text:
        return text
    return ROOM_CODE.sub(_canonical_room, COURSE_CODE.sub(_canonical, text))


def codes_in(text: str) -> list[str]:
    """Canonical course codes mentioned in the text. Useful for metadata."""
    return sorted({_canonical(m) for m in COURSE_CODE.finditer(text or "")})