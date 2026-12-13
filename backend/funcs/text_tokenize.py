"""
Tokenisers for the BM25 (lexical) index.

``greek_tokenize`` lower-cases, removes accents, folds final sigma, trims and
lightly stems Greek words. ``generic_tokenize`` does the same without
stemming. ``get_tokenizer`` wraps either one so identifiers declared in the
retrieval rules (e.g. course codes) are normalised first and survive as one
token.
"""
from __future__ import annotations
import re
import unicodedata
from typing import Callable

# FIX: this module used to declare its own GREEK_TO_LATIN, COURSE_CODE,
# _canonical, fold and codes_in -- byte-for-byte copies of funcs/identifiers.py
# that had already drifted (identifiers.fold folds room labels, this one never
# did). One definition now, imported. See the note at the top of identifiers.py
# about the same off-by-one being fixed independently in five files.
from funcs.identifiers import (  # noqa: F401  (re-exported for rules.py)
    COURSE_CODE,
    GREEK_TO_LATIN,
    LATIN_TO_GREEK,
    codes_in,
    fold,
)
 
GREEK_SUFFIXES = sorted(
    ["ιων", "εων", "ουσ", "εισ", "ων", "ου", "ησ", "οσ", "ασ", "εσ",
     "οι", "αι", "α", "η", "ο", "ε", "ι"],
    key=len,
    reverse=True,
)
 
_WORD_RE = re.compile(r"[^\W_]{2,}|[\w][\w.@+-]*[\w]", re.UNICODE)
_GREEK_WORD_RE = re.compile(r"[a-zα-ω0-9_@.]{2,}")
_GREEK_CHARS = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")
 
def deaccent(s:str) -> str:
    """Lower-case and remove accents."""
    return "".join(
        c for c in unicodedata.normalize("NFD", s.lower())
        if unicodedata.category(c) != "Mn"
    )
    
def _trim(token:str) -> str:
    """
    Strip leading/trailing dots.
 
    The Greek word pattern includes `.` so that emails survive as one token,
    but that also keeps sentence-final punctuation: "Φείδας." tokenised to
    'φειδασ.', which the stemmer then could not reduce to 'φειδ' because the
    suffix was no longer at the end. A query for "Φείδα" therefore missed
    every mention of the name that happened to end a sentence. Interior dots
    are untouched, so fidas@upatras.gr and 8.5.1 survive intact.
    """
    return token.strip('.')

def _greek_stem(token:str) -> str:
    """
    Strip one common Greek inflection suffix from words longer than 4 letters, keeping a stem of at least 4.
    """
    if len(token) > 4 and re.search(r"[α-ω]", token):
        for suf in GREEK_SUFFIXES:
            if token.endswith(suf) and len(token) - len(suf) >= 4: return token[: -len(suf)]
    return token

def greek_tokenize(text:str) -> list[str]:
    """
    Tokens of Greek text: deaccented, final sigma folded, trimmed, stemmed; tokens shorter than 2 dropped.
    """
    text = deaccent(text).replace("ς","σ")
    out = []
    for raw in _GREEK_WORD_RE.findall(text):
        token = _trim(raw)
        if len(token) >= 2: out.append(_greek_stem(token))
    return out

def generic_tokenize(text:str) -> list[str]:
    """Tokens of any text: deaccented and trimmed; tokens shorter than 2 dropped."""
    return [t for t in (_trim(m) for m in _WORD_RE.findall(deaccent(text))) if len(t) >= 2]

def detect_language(samples: list[str], threshold: float = 0.15) -> str:
    """
    'greek' if enough Greek script shows up in the corpus, else 'generic'.
 
    Sampled rather than exhaustive: a corpus is homogeneous enough that a few
    thousand characters settle it.
    """
    blob = ' '.join(samples)[:20000]
    letters = sum(1 for c in blob if c.isalpha())
    if not letters: return 'generic'
    greek = len(_GREEK_CHARS.findall(blob))
    return 'greek' if greek / letters >= threshold else 'generic'

TOKENIZERS: dict[str, Callable[[str], list[str]]] = {
    'greek': greek_tokenize,
    'generic': generic_tokenize
}

def get_tokenizer(language:str, samples:list[str] | None = None, identifier_rules: tuple = ()) -> Callable[[str], list[str]]:
    """
    Build the tokeniser used for BOTH documents and queries.
 
    Identifier rules are folded in here, not just at boost time. A course code
    typed with Greek capitals ("ECE_ΑΚ705") and the same code typed with Latin
    ones must produce the same token, or BM25 never matches them and the whole
    burden falls on the identifier boost. The original pipeline did this with a
    hard-coded CODE_RE substitution; now every configured identifier pattern
    gets the same treatment, whatever the corpus.
    """
    
    if language == 'auto': language = detect_language(samples or [])
    base = TOKENIZERS.get(language, generic_tokenize)
    
    if not identifier_rules: return base
    
    def tokenize(text:str) -> list[str]:
        """Normalise rule identifiers in the text, then tokenise with the base tokenizer."""
        for rule in identifier_rules:
            text = rule.regex.sub(lambda m, r=rule: _apply_norm(m.group(0), r.normalise), text)
        return base(text)
    
    return tokenize

def _apply_norm(value:str, how:str) -> str:
    """Apply an identifier normalisation ('greek_upper', 'upper', 'lower', or none)."""
    if how == 'greek_upper': return value.upper().translate(GREEK_TO_LATIN)
    if how == 'upper': return value.upper()
    if how == 'lower': return value.lower()
    return value