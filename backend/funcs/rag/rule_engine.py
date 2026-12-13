"""
Applying the stored RuleSet during retrieval.

WHY THIS FILE EXISTS
--------------------
`funcs/rules.py` is the most carefully debugged file in the codebase. The
`normalise`/`normalize` split, `sibling_groups` vs `siblings_groups`, the
misplaced paren in `is_empty`, the preset's `\\d{2,4}` -- every one of those
fixes restored a value that nothing read.

`rules.parse` had exactly one caller: `fast_api.write_retrieval_config`, where
it validated the request body and threw the result away. `text_tokenize.
get_tokenizer` -- the function whose docstring says identifier rules are folded
in so that a course code typed in either alphabet produces the same BM25 token
-- had no callers at all. `HybridRetriever` built BM25 with a fixed stemmer and
stopword list and never saw a RuleSet.

What made it hard to notice is that the system RESPONDED to rule changes:
`indexing._cache_key` folds in `RetrievalConfig.updated_on`, so editing rules
in the dashboard invalidated the cached retriever and rebuilt it. It rebuilt
the identical object.

So: identifier_boosts, facet_boosts and sibling_groups were configured,
validated, stored, displayed, cache-invalidated, and inert. This module is
where they take effect.

WHERE EACH RULE APPLIES
-----------------------
Deliberately all POST-FUSION, over the node list, rather than inside BM25.
Nothing here depends on the internals of `llama_index.retrievers.bm25`, whose
constructor signature has changed between releases; a rule that stops working
because a dependency moved is exactly the failure this file is fixing.

    IdentifierBoost -> pin. The query names ECE_AK705; every chunk carrying
                       that course_code is forced to the front of the pool,
                       even if neither retrieval leg surfaced it. "Asking for
                       that record" is not a similarity question.

    FacetBoost      -> nudge. The query says "7ου εξαμήνου"; chunks whose
                       `semester` is 7 get a small additive bonus. Soft and
                       non-excluding on purpose: a mis-parse costs a little
                       relevance rather than every result, which is the
                       opposite of what apply_semester_filter used to do.

    SiblingGroup    -> complete. A course record split across three chunks
                       answers badly from one of them: contact hours in the
                       first, ECTS in the second. If any chunk of a group is
                       retrieved, its siblings come too.

Order matters and is fixed: nudge, then pin, then complete. Pinning after
nudging means a boost cannot displace an exact identifier match; completing
last means siblings are pulled for whatever actually survived.
"""

from __future__ import annotations

import logging
from typing import Iterable, Sequence

from llama_index.core.schema import NodeWithScore

from funcs.rules import RuleSet

log = logging.getLogger(__name__)

# What a pinned node scores. Above any RRF score, which is bounded by
# sum(weights)/(k+1) and in practice sits well under 0.1 -- so a pin lands
# above every organic hit without needing to know the fusion constant.
PIN_SCORE = 1000.0

# Ceiling on how many siblings one group may add. A `group_by` on a key with
# low cardinality ("kind") would otherwise pull the whole corpus in behind one
# hit. SiblingGroup.max_siblings is the per-rule setting; this is the backstop.
MAX_SIBLING_TOTAL = 60


class RuleEngine:
    """
    Compiled rules plus the corpus index they run against.

    Built once per retriever (i.e. per ruleset revision and per ingest, which
    is what `indexing._cache_key` already keys on) rather than per query: the
    metadata_key -> value -> nodes maps below are a full pass over the corpus.
    """

    def __init__(self, rules: RuleSet | None, nodes: Sequence):
        """
        Compile ``rules`` against the corpus ``nodes``.

        Builds lookup tables once (identifier value -> nodes, group value -> nodes)
        so applying the rules per query needs no scan of the corpus.
        """
        self.rules = rules
        self.nodes = list(nodes or ())

        # metadata_key -> normalised value -> [node]
        self._by_identifier: dict[str, dict[str, list]] = {}
        # group_by key -> value -> [node]
        self._by_group: dict[str, dict[str, list]] = {}

        if rules is None or rules.is_empty:
            log.info("No retrieval rules configured; rule engine is a no-op")
            return

        self._build_identifier_index()
        self._build_sibling_index()

        log.info(
            "Rule engine ready: %d identifier boost(s), %d facet boost(s), "
            "%d sibling group(s) over %d nodes",
            len(rules.identifier_boosts), len(rules.facet_boosts),
            len(rules.sibling_groups), len(self.nodes),
        )

    # -- construction -------------------------------------------------------

    def _build_identifier_index(self) -> None:
        """Index nodes by the normalised value of each identifier rule's metadata key."""
        from funcs.rules import _normalise  # same folding the rule declares

        for rule in self.rules.identifier_boosts:
            bucket: dict[str, list] = {}
            for node in self.nodes:
                raw = (node.metadata or {}).get(rule.metadata_key)
                if raw in (None, ""):
                    continue
                key = _normalise(str(raw), rule.normalise)
                bucket.setdefault(key, []).append(node)
            self._by_identifier[rule.name] = bucket
            log.debug("identifier %r indexed %d distinct value(s)",
                      rule.name, len(bucket))

    def _build_sibling_index(self) -> None:
        """
        Index nodes by their ``group_by`` value for each sibling group they participate in.
        """
        for group in self.rules.sibling_groups:
            bucket: dict[str, list] = {}
            for node in self.nodes:
                metadata = node.metadata or {}
                if not group.participates(metadata):
                    continue
                value = metadata.get(group.group_by)
                if value in (None, ""):
                    continue
                bucket.setdefault(str(value), []).append(node)
            self._by_group[group.group_by] = bucket

    # -- application --------------------------------------------------------

    def apply(self, query: str, hits: list[NodeWithScore]) -> list[NodeWithScore]:
        """Nudge, pin, complete. Returns a new list, best first."""
        if self.rules is None or self.rules.is_empty:
            return hits

        hits = self._nudge(query, hits)
        hits = self._pin(query, hits)
        hits = self._complete(hits)
        return hits

    def _nudge(self, query: str, hits: list[NodeWithScore]) -> list[NodeWithScore]:
        """
        Raise the score of hits whose metadata matches a facet (e.g. semester) named in the query.
        """
        wanted: list[tuple[str, object, float]] = []
        for rule in self.rules.facet_boosts:
            value = rule.value_in(query)
            if value is not None:
                wanted.append((rule.metadata_key, value, rule.weight))

        if not wanted:
            return hits

        for hit in hits:
            metadata = hit.node.metadata or {}
            bonus = 0.0
            for key, value, weight in wanted:
                # Compared as strings: the corpus holds 7 from one parser and
                # "7" from the next. See metadata_schema.normalize.
                if str(metadata.get(key, "")).strip() == str(value):
                    bonus += weight
            if bonus and hit.score is not None:
                hit.score += bonus

        hits.sort(key=lambda h: h.score if h.score is not None else 0.0,
                  reverse=True)
        log.debug("facet nudge applied for %s", [w[:2] for w in wanted])
        return hits

    def _pin(self, query: str, hits: list[NodeWithScore]) -> list[NodeWithScore]:
        """
        Add the nodes carrying an identifier named in the query (e.g. a course
        code) to the hits, if retrieval missed them, so they cannot be lost.
        """
        present = {h.node.node_id for h in hits}
        pinned: list[NodeWithScore] = []

        for rule in self.rules.identifier_boosts:
            values = rule.found_in(query)
            if not values:
                continue
            bucket = self._by_identifier.get(rule.name, {})
            for value in values:
                for node in bucket.get(value, ()):
                    if node.node_id in present:
                        continue
                    present.add(node.node_id)
                    pinned.append(
                        NodeWithScore(node=node, score=PIN_SCORE * rule.weight)
                    )
            if values:
                log.info("identifier %r matched %s in the query",
                         rule.name, sorted(values))

        if not pinned:
            # The identifier was named and the chunks carrying it were already
            # retrieved. Raise them anyway -- an exact match should not sit at
            # rank nine because a paraphrase scored better.
            return self._raise_existing(query, hits)

        return pinned + self._raise_existing(query, hits)

    def _raise_existing(self, query: str,
                        hits: list[NodeWithScore]) -> list[NodeWithScore]:
        """Move hits that match an identifier named in the query to the top of the list."""
        from funcs.rules import _normalise

        targets: list[tuple] = []
        for rule in self.rules.identifier_boosts:
            values = rule.found_in(query)
            if values:
                targets.append((rule, values))
        if not targets:
            return hits

        def is_match(hit: NodeWithScore) -> bool:
            """
            True if the hit's metadata carries one of the identifiers found in the query.
            """
            metadata = hit.node.metadata or {}
            return any(rule.matches(metadata, values) for rule, values in targets)

        matched = [h for h in hits if is_match(h)]
        if not matched:
            return hits
        rest = [h for h in hits if not is_match(h)]
        return matched + rest

    def _complete(self, hits: list[NodeWithScore]) -> list[NodeWithScore]:
        """
        Add the missing siblings of each hit (nodes sharing its group, e.g. the
        other parts of the same table), scored just below the hit that pulled them in.
        """
        if not self.rules.sibling_groups:
            return hits

        present = {h.node.node_id for h in hits}
        added: list[NodeWithScore] = []
        # Siblings inherit a score just under the hit that pulled them in, so
        # they sit beside it rather than at the bottom of the list.
        for group in self.rules.sibling_groups:
            bucket = self._by_group.get(group.group_by, {})
            if not bucket:
                continue
            for hit in list(hits):
                metadata = hit.node.metadata or {}
                if not group.participates(metadata):
                    continue
                value = metadata.get(group.group_by)
                if value in (None, ""):
                    continue
                siblings = bucket.get(str(value), ())
                taken = 0
                base = hit.score if hit.score is not None else 0.0
                for node in siblings:
                    if taken >= group.max_siblings:
                        break
                    if node.node_id in present:
                        continue
                    present.add(node.node_id)
                    added.append(NodeWithScore(node=node, score=base * 0.99))
                    taken += 1
                    if len(added) >= MAX_SIBLING_TOTAL:
                        break
                if len(added) >= MAX_SIBLING_TOTAL:
                    break

        if not added:
            return hits

        log.info("sibling grouping added %d chunk(s)", len(added))
        merged = hits + added
        merged.sort(key=lambda h: h.score if h.score is not None else 0.0,
                    reverse=True)
        return merged


def fold_query(rules: RuleSet | None, query: str) -> str:
    """
    Apply the ruleset's identifier normalisation to a query string.

    The counterpart to what `identifiers.fold` does for the built-in patterns,
    for the patterns an admin configured. Runs before retrieval so that BM25
    sees the same spelling the index holds -- which is what
    `text_tokenize.get_tokenizer` was written to do and was never called to do.
    """
    if not query or rules is None or not rules.identifier_boosts:
        return query
    from funcs.rules import _normalise

    out = query
    for rule in rules.identifier_boosts:
        out = rule.regex.sub(
            lambda m, r=rule: _normalise(m.group(0), r.normalise), out
        )
    return out