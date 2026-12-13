r"""
Cross-alphabet identifier folding.

The ONLY piece of custom retrieval logic kept after the move to llama-index,
and the single source of truth for what a course code and a room label look
like. `funcs.normalize`, `funcs.text_tokenize` and the ECE_UPATRAS ruleset
preset all read COURSE_CODE from here rather than declaring their own -- four
copies of one regex is how `\d{3,4}` came to exclude ECE_IMP01 in five files
independently.

Why it has to exist: a course code typed with Greek capitals (ECE_AK705 with
Greek Α and Κ) and the same code typed with Latin ones are different strings
at the codepoint level. Α/A, Κ/K, Ρ/P and friends are visually identical and
semantically the same character to a human, and different to every tokenizer
in existence. Postgres's `greek` text search config stems Greek words; it does
not transliterate. Dense embeddings treat rare identifiers as noise. So
nothing in the stack solves this for us.

The fix is preprocessing, not retrieval: fold the identifier to one canonical
form BOTH when indexing a chunk and when handling a query. After that, plain
BM25 matches them, and no custom retriever is required.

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

# The reverse map. Used by text_tokenize and by the room fold below.
LATIN_TO_GREEK = str.maketrans("ABEZHIKMNOPTYX", "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧ")

# ECE_AK705, ECE_Y101, ECE_GE203 ... letters may come from either alphabet.
# `\d{2,4}` rather than `\d{3,4}`: the Imperial codes are ECE_IMP01/02/03.
COURSE_CODE = re.compile(r"\bECE[_\-\s]?[A-ZΑ-Ω]{0,4}\d{2,4}\b", re.IGNORECASE)

# Room labels had the same confusable problem and needed a more careful fix
# than they had.
#
# BUG: the canonical form used to be produced by GREEK_TO_LATIN alone, which
# maps Η->H and leaves Λ untouched because Λ has no Latin twin. So:
#
#     GREEK-GREEK  -> H + Greek Λ + 4
#     GREEK-LATIN  -> H + Latin L + 4
#
# Two canonical forms, not one. A student typing an all-Latin room label never
# matched the indexed mixed one, which is the exact failure this module exists
# to prevent -- and it was invisible, because the two strings render
# identically on screen.
#
# The fix normalises the two characters in OPPOSITE directions: the leading
# Η/H folds to Latin H (it has a twin), and the Λ/L folds to Greek Λ (it does
# not, so Greek is the only spelling both sides can agree on). Every input
# reaches one string.
ROOM_CODE = re.compile(r"\b[ΗH][ΛL]\s?\d{1,2}\b", re.IGNORECASE)

# Α.Φ.Ε. (Αίθουσα Φοιτητικών Εξετάσεων) is printed as "Α.Φ.Ε.", "Α.Φ.Ε" and
# "Α..Φ.Ε" across the three exam schedules. table_fields.fold_room already
# collapses those on the ingest side; this is the query side of the same fold.
AFE_CODE = re.compile(r"\bΑ\.{1,2}\s?Φ\.\s?Ε\.?", re.IGNORECASE)

_ROOM_CANONICAL_HEAD = "H"      # Latin H
_ROOM_CANONICAL_TAIL = "\u039b"  # Greek capital lambda


def _canonical(match: re.Match) -> str:
    """
    Canonical form of a matched course code: upper case, Greek look-alikes to Latin, '-' and ' ' to '_'.
    """
    return (match.group(0).upper()
            .translate(GREEK_TO_LATIN)
            .replace("-", "_")
            .replace(" ", "_"))


def _canonical_room(match: re.Match) -> str:
    """Canonical form of a matched room label: upper case, no spaces, fixed prefix."""
    text = match.group(0).upper().replace(" ", "")
    return _ROOM_CANONICAL_HEAD + _ROOM_CANONICAL_TAIL + text[2:]


def _canonical_afe(match: re.Match) -> str:
    """Canonical spelling of the 'Α.Φ.Ε.' abbreviation, whatever form was matched."""
    return "\u0391.\u03a6.\u0395."


def fold(text: str) -> str:
    """
    Rewrite every identifier in `text` to its canonical form.

    Everything that is not an identifier is untouched, so Greek prose survives
    intact for the Greek stemmer to handle.
    """
    if not text:
        return text
    text = COURSE_CODE.sub(_canonical, text)
    text = ROOM_CODE.sub(_canonical_room, text)
    text = AFE_CODE.sub(_canonical_afe, text)
    return text


def codes_in(text: str) -> list[str]:
    """Canonical course codes mentioned in the text. Useful for metadata."""
    return sorted({_canonical(m) for m in COURSE_CODE.finditer(text or "")})


def rooms_in(text: str) -> list[str]:
    """Canonical room labels mentioned in the text."""
    return sorted({_canonical_room(m) for m in ROOM_CODE.finditer(text or "")})