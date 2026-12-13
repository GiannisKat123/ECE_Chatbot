"""
Text normalisation shared by ingestion and retrieval.

Questions and documents are compared in a canonical form: upper case,
accents removed, whitespace collapsed. Course codes additionally fold Greek
letters that look like Latin ones (Α->A, Ε->E, ...) so "ΕCE705" written with
a Greek E still matches "ECE705".
"""
from __future__ import annotations
import re
import unicodedata

_HOMOGLYPHS = str.maketrans({
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K",
    "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
    "α": "A", "β": "B", "ε": "E", "ζ": "Z", "η": "H", "ι": "I", "κ": "K",
    "μ": "M", "ν": "N", "ο": "O", "ρ": "P", "τ": "T", "υ": "Y", "χ": "X",
})

_WS = re.compile(r'\s+')
# FIX: this file declared a THIRD course-code regex, subtly different from the
# one in identifiers.py (it required at least one letter, so a bare ECE705 was
# invisible here and visible there) and from the one in the ECE_UPATRAS preset.
# find_course_codes now delegates, so there is exactly one definition to keep
# correct.
from funcs.identifiers import COURSE_CODE as _COURSE_CODE, codes_in as _codes_in
_TITLE_NOISE = {"ΠΠΣ", "ΕΡΓΑΣΤΗΡΙΟ", "ΕΞΕΤΑΣΗ", "ΕΡΓΑΣΙΩΝ", "ΜΕΡΟΣ"}

def strip_accents(text:str) -> str:
    """Remove diacritics (tonos, dialytika) and keep the base letters."""
    decomposed = unicodedata.normalize('NFD', text)
    return unicodedata.normalize(
        "NFC", "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    )
    
def norm_text(text:str|None) -> str:
    """Upper case, accents removed, whitespace collapsed; '' for None or empty input."""
    if not text: return ""
    return _WS.sub(" ", strip_accents(text.upper())).strip()

def norm_code(code:str | None) -> str:
    """
    Canonical form of a code: upper case, no accents, Greek look-alikes to Latin, spaces/underscores to one '_'.
    """
    if not code: return ""
    folded = strip_accents(code.upper()).translate(_HOMOGLYPHS)
    folded = re.sub(r"[\s_]+", "_", folded).strip("_")
    return folded

def find_course_codes(text:str) -> list[str]:
    """Canonical course codes in `text`, in order of first appearance."""
    seen: dict[str, None] = {}
    for code in _codes_in(text or ""):
        seen.setdefault(norm_code(code), None)
    return list(seen)

def norm_title(text:str | None) -> str:
    """
    Canonical form of a course title for matching.

    Normalises like ``norm_text``, folds look-alike letters, turns '&' into
    'KAI', drops punctuation and noise words such as ΕΡΓΑΣΤΗΡΙΟ or ΕΞΕΤΑΣΗ.
    """
    base = norm_text(text).translate(_HOMOGLYPHS)
    base = base.replace('&'," KAI ")
    base = re.sub(r"[^\w\s]", " ", base, flags=re.UNICODE)
    tokens = [t for t in base.split() if t and t not in _TITLE_NOISE]
    return " ".join(tokens)

def slugify(text:str, max_len:int = 60) -> str:
    """
    Lower-case, accent-free, dash-separated slug of at most ``max_len`` characters ('x' if empty).
    """
    base = strip_accents(text).lower()
    base = re.sub(r"[^a-z0-9α-ω]+", "-", base).strip("-")
    return base[:max_len] or 'x'