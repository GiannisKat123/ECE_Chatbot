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
# FIX: `{1,3}` letters + exactly `{3}` digits. ECE_IMP01 has three letters and
# two digits, so find_course_codes() never saw it.
_COURSE_CODE = re.compile(r"\bECE[_\s]?([A-ZΑ-Ω]{1,4})\s?(\d{2,4})\b", re.IGNORECASE)
_TITLE_NOISE = {"ΠΠΣ", "ΕΡΓΑΣΤΗΡΙΟ", "ΕΞΕΤΑΣΗ", "ΕΡΓΑΣΙΩΝ", "ΜΕΡΟΣ"}

def strip_accents(text:str) -> str:
    decomposed = unicodedata.normalize('NFD', text)
    return unicodedata.normalize(
        "NFC", "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    )
    
def norm_text(text:str|None) -> str:
    if not text: return ""
    return _WS.sub(" ", strip_accents(text.upper())).strip()

def norm_code(code:str | None) -> str:
    if not code: return ""
    folded = strip_accents(code.upper()).translate(_HOMOGLYPHS)
    folded = re.sub(r"[\s_]+", "_", folded).strip("_")
    return folded

def find_course_codes(text:str) -> list[str]:
    seen: dict[str, None] = {}
    for m in _COURSE_CODE.finditer(text): seen.setdefault(norm_code(f"ECE_{m.group(1)}{m.group(2)}"), None)
    return list(seen)

def norm_title(text:str | None) -> str:
    base = norm_text(text).translate(_HOMOGLYPHS)
    base = base.replace('&'," KAI ")
    base = re.sub(r"[^\w\s]", " ", base, flags=re.UNICODE)
    tokens = [t for t in base.split() if t and t not in _TITLE_NOISE]
    return " ".join(tokens)

def slugify(text:str, max_len:int = 60) -> str:
    base = strip_accents(text).lower()
    base = re.sub(r"[^a-z0-9α-ω]+", "-", base).strip("-")
    return base[:max_len] or 'x'