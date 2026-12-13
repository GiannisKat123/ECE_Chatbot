"""
Admin-editable retrieval rules: their schema, validation and presets.

A rule set (stored as JSON in RetrievalConfig) describes what the corpus
looks like, so retrieval can use it without code changes:

* ``identifier_boosts`` -- a regex for identifiers (e.g. course codes) and the
  metadata key holding them; a node whose identifier is named in the question
  is pinned into the results.
* ``facet_boosts``      -- a regex capturing a value from the question (e.g. a
  semester) and the metadata key to favour nodes with that value.
* ``sibling_groups``    -- a metadata key that groups nodes belonging together;
  when one is retrieved, the rest of its group is added.

``parse()`` validates raw JSON into a ``RuleSet`` and raises ``RuleError``
with a readable message (shown as a 422 by the API). ``PRESETS`` holds the
starting points offered in the UI. Patterns are length-limited and compiled
case-insensitively.
"""
from __future__ import annotations
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
# Renamed from `tokenize` -- a module by that name shadows the standard
# library's, which `inspect`, `linecache` and `pdb` all import. FastAPI
# builds every route signature through `inspect`, so the collision breaks
# route registration in a way that points nowhere near this file.
from funcs.identifiers import COURSE_CODE as _COURSE_CODE, GREEK_TO_LATIN


def _deaccent(value: str) -> str:
    """Strip accents but keep case -- patterns may rely on either."""
    return "".join(
        c for c in unicodedata.normalize("NFD", value or "")
        if unicodedata.category(c) != "Mn"
    )

MAX_PATTERN_LEN = 400


class RuleError(ValueError):
    """A ruleset that cannot be compiled."""
    # FIX: the docstring said "A ruleset that can be compiled", i.e. the exact
    # opposite of what this exception means.


def _normalise(value: str, how: str) -> str:
    """
    Apply a rule's normalisation: 'upper', 'lower', 'greek_upper' (upper case + Greek look-alikes to Latin), or none.
    """
    if how == 'upper':
        return value.upper()
    elif how == 'lower':
        return value.lower()
    elif how == 'greek_upper':
        return value.upper().translate(GREEK_TO_LATIN)
    return value


def _compile(pattern: str, label: str) -> re.Pattern:
    """Compile a rule's regex case-insensitively; RuleError if it is too long or invalid."""
    if len(pattern) > MAX_PATTERN_LEN:
        raise RuleError(f"{label}: pattern is too long")
    try:
        return re.compile(pattern, re.I)
    except re.error as exc:
        raise RuleError(f"{label}: invalid regular expression -- {exc}") from exc


@dataclass(frozen=True)
class IdentifierBoost:
    """
    An exact identifier in the query pins every chunk carrying it.

    Lexical and dense retrieval both under-weight rare identifiers; a query
    that names one is not asking for something similar, it is asking for that
    record. Matching chunks are forced into the pool even at rank zero.
    """
    name: str
    pattern: str
    metadata_key: str
    # FIX: this field was spelled `normalize` while tokenize.get_tokenizer
    # reads `rule.normalise` (AttributeError as soon as any identifier rule
    # existed) and parse() read the JSON key 'normalize' while the preset in
    # this same file and the frontend both write 'normalise' (so the configured
    # value was always discarded and every identifier fell back to 'none').
    #
    # Net effect: ECE_ΑΚ705 typed with Greek capitals never matched ECE_AK705
    # typed with Latin ones -- the headline feature, silently off.
    #
    # Standardised on the British spelling, which is what the frontend type,
    # the ECE_UPATRAS preset and tokenize.py already used.
    normalise: str = "none"
    weight: float = 1.0
    regex: re.Pattern = field(default=None, repr=False, compare=False)

    def found_in(self, query: str) -> set[str]:
        """Normalised identifiers matched in the query."""
        return {_normalise(m.group(0), self.normalise) for m in self.regex.finditer(query)}

    def matches(self, metadata: dict, values: set[str]) -> bool:
        """True if the node's identifier metadata, normalised, is one of ``values``."""
        raw = metadata.get(self.metadata_key)
        return raw is not None and _normalise(str(raw), self.normalise) in values


@dataclass(frozen=True)
class FacetBoost:
    """
    A phrase naming a metadata value lifts chunks carrying that value.

    Soft and additive, unlike a `where` filter: it reorders the pool without
    excluding anything, so a mis-parse costs relevance rather than results.
    """
    name: str
    pattern: str
    metadata_key: str
    weight: float = 0.02
    cast: str = 'int'
    regex: re.Pattern = field(default=None, repr=False, compare=False)

    def value_in(self, query: str) -> Any | None:
        """
        The facet value captured from the query (accents ignored), cast if configured; None if absent.
        """
        # Deaccented before matching. Every other component in the stack folds
        # accents first (greek_tokenize, query_keys, the greek_unaccent text
        # search config); this one did not, so a pattern written with a bare
        # "εξαμην" never matched the "εξαμήνου" people actually type and the
        # boost was dead for all accented input.
        m = self.regex.search(_deaccent(query))
        if not m:
            return None
        raw = m.group(1) if m.groups() else m.group(0)
        if self.cast == 'int':
            try:
                return int(raw)
            except ValueError:
                return None
        return str(raw)


# FIX: renamed from SiblingsGroup. The frontend type, the ECE_UPATRAS preset
# and the RetrievalConfig JSON all use the singular "sibling"; this class and
# the RuleSet field were the only plural spellings in the codebase.
@dataclass(frozen=True)
class SiblingGroup:
    """
    Chunks sharing `group_by` are retrieved together.

    A record split across chunks answers badly from one piece -- hours in one,
    credits in the next. `when` narrows which chunks participate.
    """
    group_by: str
    when: dict[str, Any] = field(default_factory=dict)
    max_siblings: int = 12

    def participates(self, metadata: dict) -> bool:
        """True if the node's metadata satisfies every ``when`` condition of this group."""
        return all(metadata.get(k) == v for k, v in self.when.items())


# Alias so any code still importing the old name keeps working.
SiblingsGroup = SiblingGroup


@dataclass(frozen=True)
class RuleSet:
    """
    A parsed, validated set of retrieval rules (see the module docstring).

    Attributes:
        language:          Tokeniser language, 'auto' by default.
        identifier_boosts: Rules that pin nodes by identifier.
        facet_boosts:      Rules that nudge nodes by a facet value.
        sibling_groups:    Rules that add the rest of a hit's group.
    """
    language: str = 'auto'
    identifier_boosts: tuple[IdentifierBoost, ...] = ()
    facet_boosts: tuple[FacetBoost, ...] = ()
    # FIX: was `siblings_groups`. parse() read the JSON key 'siblings_groups'
    # while the preset below and the frontend both write 'sibling_groups', so
    # sibling grouping was configured, saved, displayed in the UI, and then
    # silently never applied.
    sibling_groups: tuple[SiblingGroup, ...] = ()
    source_labels: dict[str, str] = field(default_factory=dict)

    @property
    def siblings_groups(self) -> tuple[SiblingGroup, ...]:
        """Deprecated alias for `sibling_groups`."""
        return self.sibling_groups

    @property
    def is_empty(self) -> bool:
        """True when the set has no rules of any type."""
        # FIX: this was
        #     not(self.identifier_boosts or self.facet_boosts, self.siblings_groups)
        # The closing paren is misplaced, so `not` was applied to the TUPLE
        # `(x or y, z)`. A non-empty tuple is always truthy, so is_empty always
        # returned False -- checked. Every log line claimed rules were active.
        return not (self.identifier_boosts or self.facet_boosts or self.sibling_groups)


def parse(raw: dict | None) -> RuleSet:
    """Build a RuleSet from stored JSON. Raises RuleError on bad input."""
    raw = raw or {}
    # FIX: this raised `RuleSet(...)`, not RuleError. RuleSet is a frozen
    # dataclass whose first field is `language`, so it constructed
    # RuleSet(language="ruleset must be a JSON object") and then tried to raise
    # a non-exception -> TypeError, uncaught by the route's `except RuleError`,
    # so a malformed ruleset was a 500 instead of a 422.
    if not isinstance(raw, dict):
        raise RuleError("ruleset must be a JSON object")

    identifiers = []
    for i, item in enumerate(raw.get('identifier_boosts') or []):
        label = f"identifier_boosts[{i}]"
        _require(item, ("name", "pattern", "metadata_key"), label)
        identifiers.append(
            IdentifierBoost(
                str(item['name']),
                str(item['pattern']),
                str(item['metadata_key']),
                # Accept either spelling on the way in so rulesets already
                # stored under the old key keep working.
                str(item.get('normalise', item.get('normalize', 'none'))),
                float(item.get('weight', 1.0)),
                _compile(str(item['pattern']), label),
            )
        )

    facets = []
    for i, item in enumerate(raw.get('facet_boosts') or []):
        label = f'facet_boosts[{i}]'
        _require(item, ("name", 'pattern', 'metadata_key'), label)
        facets.append(
            FacetBoost(
                str(item['name']),
                str(item['pattern']),
                str(item['metadata_key']),
                float(item.get('weight', 0.02)),
                str(item.get('cast', 'int')),
                _compile(str(item['pattern']), label)
            )
        )

    siblings = []
    # Same tolerance here: 'sibling_groups' is canonical, 'siblings_groups' is
    # accepted for anything written by the old parser.
    raw_siblings = raw.get('sibling_groups')
    if raw_siblings is None:
        raw_siblings = raw.get('siblings_groups')
    for i, item in enumerate(raw_siblings or []):
        label = f"sibling_groups[{i}]"
        _require(item, ('group_by',), label)
        when = item.get('when') or {}
        if not isinstance(when, dict):
            raise RuleError(f"{label}: 'when' must be an object")
        siblings.append(
            SiblingGroup(
                str(item['group_by']),
                when,
                int(item.get('max_siblings', 12))
            )
        )

    labels = raw.get('source_labels') or {}
    if not isinstance(labels, dict):
        raise RuleError("source_labels must be an object")

    language = str(raw.get('language', 'auto'))
    if language not in {'auto', 'greek', 'generic'}:
        raise RuleError(f"unknown language: {language}")

    return RuleSet(
        language,
        tuple(identifiers),
        tuple(facets),
        tuple(siblings),
        {str(k): str(v) for k, v in labels.items()}
    )


def _require(item: Any, keys: tuple[str, ...], label: str) -> None:
    """
    Check a rule is an object with every key in ``keys``; RuleError naming the missing ones otherwise.
    """
    if not isinstance(item, dict):
        raise RuleError(f"{label}: must be an object")
    missing = [k for k in keys if not item.get(k)]
    if missing:
        raise RuleError(f"{label}: missing {', '.join(missing)}")


GENERIC: dict = {"language": "auto"}

ECE_UPATRAS: dict = {
    "language": "greek",
    "identifier_boosts": [
        {
            "name": "course_code",
            # FIX: this was a fourth hand-written spelling of the course-code
            # pattern, and it disagreed with identifiers.COURSE_CODE about
            # ECE705 (no letters) and ECE-GE203 (hyphen). Taken from the one
            # definition so the preset cannot drift from the folding that runs
            # at index time.
            "pattern": _COURSE_CODE.pattern,
            "metadata_key": "course_code",
            "normalise": "greek_upper",
            "weight": 1.0,
        }
    ],
    "facet_boosts": [
        {
            "name": "semester",
            "pattern": r"(\d{1,2})\s*ο[υ]?\s+εξαμην",
            "metadata_key": "semester",
            "weight": 0.02,
            "cast": "int",
        }
    ],
    "sibling_groups": [
        {"group_by": "course_code", "when": {"type": "course_description"}}
    ],
    # Keys are index_name values, which is what reranker.origin() reads. They
    # said guide / staff / website while the corpus uses study_programme /
    # staff_members / website, so every lookup missed and the configured
    # labels were never applied. Both spellings are listed so an existing
    # deployment that really does use the short names keeps working.
    "source_labels": {
        "study_programme": "Οδηγός Σπουδών, σελ. {pages}",
        "staff_members": "Κατάλογος προσωπικού — {person} ({url})",
        "guide": "Οδηγός Σπουδών, σελ. {pages}",
        "staff": "Κατάλογος προσωπικού — {person} ({url})",
        "website": "Ιστότοπος — {title} ({url})",
    },
}

PRESETS = {"generic": GENERIC, "ece_upatras": ECE_UPATRAS}