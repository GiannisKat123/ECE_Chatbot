"""
Hybrid retrieval for the department corpus (single query).

Given a question, this module finds the passages most likely to answer it by
combining three retrieval "legs" and fusing their rankings:

1. **Dense**  -- vector similarity over the embedding index.
2. **Sparse** -- BM25 with a Greek Snowball stemmer and Greek stopwords, run
   separately for each document in scope so a large document cannot take
   every slot.
3. **Kind pools** -- extra BM25 rankings over only the nodes of the record
   kinds the question seems to be about (exam, staff, syllabus, ...).

The rankings are merged with weighted Reciprocal Rank Fusion, then:

* nodes tagged with a semester the question did not ask for are dropped
  (untagged nodes are kept);
* past exams are demoted (not removed) unless the question is about the past;
* the admin's retrieval rules (``RuleEngine``) pin, nudge or complete results;
* the list is cut to ``settings.POOL_SIZE`` and handed to the reranker.

Main entry points: ``HybridRetriever.retrieve_with_hints`` and
``RetrievalPipeline`` (retrieve + rerank). Multi-query retrieval builds on
this module in ``multi_query_rag_architecture.py``.

Hints such as semester and date are inferred from the question text by
``QueryHints.infer``. Keyword lists below are upper-case, accent-free Greek,
because questions are normalised with ``norm_text`` before matching.
"""
import logging
import re
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Iterable, Sequence

import Stemmer
from llama_index.core import VectorStoreIndex
from llama_index.core.bridge.pydantic import Field
from llama_index.core.callbacks import CallbackManager
from llama_index.core.postprocessor.types import BaseNodePostprocessor
from llama_index.core.retrievers import BaseRetriever
from llama_index.core.schema import NodeWithScore, QueryBundle
from llama_index.core.vector_stores import (FilterCondition, FilterOperator,
                                            MetadataFilter, MetadataFilters)
from llama_index.retrievers.bm25 import BM25Retriever

from database.config.config import settings
from doc_parsing.greek_stopwords import GREEK_STOPWORDS
from funcs.rag.normalize import norm_text
import time

log = logging.getLogger(__name__)

# Optional ordinal suffix after a number: "7ο", "7ου", "3η", "3ης" (Greek or
# look-alike Latin letters), e.g. in "7ο ΕΞΑΜΗΝΟ" or "3ο ΕΤΟΣ".
_ORDINAL = r"\s*(?:[ΟO][ΥY]?|[ΗH][ΣS]?)?\s*"
_SEMESTER_RE = re.compile(r"(\d{1,2})" + _ORDINAL + r"ΕΞΑΜΗΝ")
_YEAR_RE = re.compile(r"(\d{1,2})" + _ORDINAL + r"ΕΤ(?:ΟΣ|ΟΥΣ|ΗΣ|Η)")

# Record kind -> words that, if present in the normalised question, suggest
# the question is about that kind. Each matched kind gets its own BM25 pool.
_KIND_HINTS = {
    "exam": ("ΕΞΕΤΑΣ", "ΠΟΤΕ", "ΗΜΕΡΟΜΗΝΙΑ", "ΑΙΘΟΥΣΑ", "ΩΡΑ", "ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣ"),
    "staff": ("ΚΑΘΗΓΗΤ", "ΔΙΔΑΣΚ", "EMAIL", "ΤΗΛΕΦΩΝΟ", "ΓΡΑΦΕΙΟ", "ΩΡΕΣ ΣΥΝΕΡΓΑΣΙΑΣ"),
    # "ΠΟΥ ΘΑ ΜΑΘΩ", "ΣΕ ΠΟΙΟ ΜΑΘΗΜΑ ΜΑΘΑΙΝΩ ΓΙΑ X" -- a question about a TOPIC,
    # looking for the course that covers it. These matched none of the original
    # needles, so they never reached the course_syllabus pool and were answered
    # from whichever passage happened to mention the term.
    "course_syllabus": ("ΥΛΗ", "ΠΕΡΙΕΧΟΜΕΝΟ", "ΤΙ ΔΙΔΑΣΚΕΤΑΙ", "ΣΥΛΛΑΒΟΥΣ",
                        "ΠΟΥ ΘΑ ΜΑΘΩ", "ΣΕ ΠΟΙΟ ΜΑΘΗΜΑ", "ΜΑΘΑΙΝΩ",
                        "ΔΙΔΑΣΚΕΤΑΙ", "ΚΑΛΥΠΤΕΤΑΙ", "ΠΕΡΙΛΑΜΒΑΝΕΤΑΙ",
                        "ΘΕΜΑΤΙΚΕΣ", "ΕΝΟΤΗΤΕΣ"),
    "curriculum_row": ("ECTS", "ΠΙΣΤΩΤΙΚΕΣ", "ΚΑΤΕΥΘΥΝΣΗ", "ΠΡΟΓΡΑΜΜΑ ΣΠΟΥΔΩΝ"),
    # Navigational questions: WHERE something lives rather than what it says.
    # Their answer is always a site page, and without a pool those pages
    # compete on equal terms with 130 pages of study guide -- which is how
    # "πού θα βρω τις ανακοινώσεις" came back with course descriptions.
    "webpage": ("ΑΝΑΚΟΙΝΩΣ", "ΙΣΤΟΣΕΛΙΔ", "ΠΟΥ ΘΑ ΒΡΩ", "ΠΟΥ ΜΠΟΡΩ ΝΑ ΒΡΩ",
                "ΠΟΥ ΔΗΜΟΣΙΕΥ", "ΣΥΝΔΕΣΜ", "LINK", "ΣΕΛΙΔΑ ΤΟΥ ΤΜΗΜΑΤΟΣ",
                "ΠΡΟΣΦΑΤ", "ΤΕΛΕΥΤΑΙ", "ΕΝΗΜΕΡΩΣ"),
}

# Words that point to upcoming events ("next", "remaining", "from today")
# and to past ones ("last year", "previous"). Matched as substrings.
_FUTURE_WORDS = ("ΕΠΟΜΕΝ", "ΥΠΟΛΟΙΠ", "ΑΠΟ ΣΗΜΕΡΑ", "ΜΕΤΑ ΤΙΣ", "ΕΠΕΡΧΟΜΕΝ")
_PAST_WORDS = ("ΠΕΡΣΙ", "ΠΕΡΥΣΙ", "ΠΑΛΑΙΟΤΕΡ", "ΠΡΟΗΓΟΥΜΕΝ", "ΠΕΡΑΣΜΕΝ")

# A four-digit year in the question. Naming a year that has passed is asking
# about the past as plainly as the words above do -- "εξεταστική Ιουνίου
# 2025" matched none of them and had its own answer demoted.
_YEAR_IN_QUERY = re.compile(r"\b(20\d{2})\b")


@dataclass(frozen=True)
class QueryHints:
    """
    What the question text says about where its answer is likely to be.

    Attributes:
        semesters:  Semesters mentioned (1-12). A study year expands to its two
                    semesters, e.g. "3ο έτος" -> (5, 6).
        kinds:      Record kinds the wording points at (keys of _KIND_HINTS).
        after_date: Today, when the question asks about upcoming events and not
                    about the past; otherwise None.
        wants_past: True when the question asks about past events (past words or
                    an explicit past year). Turns off the demotion of past exams.
    """
    semesters: tuple[int, ...] = ()
    kinds: tuple[str, ...] = ()
    after_date: date | None = None
    wants_past: bool = False

    @classmethod
    def infer(cls, query: str, today: date | None = None) -> "QueryHints":
        """
        Build hints from a question.

        Args:
            query: The question as typed.
            today: Reference date (defaults to today); injectable for tests.
        """
        upper = norm_text(query)
        today = today or date.today()
        semesters: set[int] = {int(m.group(1)) for m in _SEMESTER_RE.finditer(upper)}
        for m in _YEAR_RE.finditer(upper):
            year = int(m.group(1))
            semesters.update({2 * year - 1, 2 * year})
        wants_past = any(w in upper for w in _PAST_WORDS) or any(
            int(m.group(1)) < today.year
            for m in _YEAR_IN_QUERY.finditer(upper)
        )
        return cls(
            semesters=tuple(sorted(s for s in semesters if 1 <= s <= 12)),
            kinds=tuple(k for k, needles in _KIND_HINTS.items()
                        if any(n in upper for n in needles)),
            after_date=today if (any(w in upper for w in _FUTURE_WORDS)
                                 and not wants_past) else None,
            wants_past=wants_past,
        )

    def to_filters(self) -> MetadataFilters | None:
        """
        The hints as vector-store filters, or None.

        NOT used to filter the vector store -- see HybridRetriever.vector.
        Kept for a caller that wants the hints expressed as filters, and for
        the cache key.

        FIX: the semester filter was one IN over a MIXED list, [7, "7"], to
        cover nodes tagged with an int and nodes tagged with a string.
        MetadataFilter.value is a union of scalars and HOMOGENEOUS lists, so
        pydantic rejected every branch and any query naming a semester raised
        ValidationError -- a 502, not a bad result. Ints only now:
        metadata_schema.normalize coerces semester to int at ingest, and
        apply_semester_filter parses both sides for anything older.
        """
        parts: list = []
        if self.semesters:
            parts.append(MetadataFilter(key='semester',
                                        value=[int(s) for s in self.semesters],
                                        operator=FilterOperator.IN))
        if self.after_date is not None:
            parts.append(MetadataFilter(key='date',
                                        value=self.after_date.isoformat(),
                                        operator=FilterOperator.GTE))
        if not parts:
            return None
        return MetadataFilters(filters=parts, condition=FilterCondition.AND)

    def filter_key(self) -> str:
        """Cache key for the parts of the hints that change vector-store retrieval."""
        return f"{self.semesters}|{self.after_date}"


def reciprocal_rank_fusion(rankings: Sequence[Sequence[NodeWithScore]],
                           weights: Sequence[float] | None = None,
                           k: int = 60) -> list[NodeWithScore]:
    """
    Merge several ranked lists with weighted Reciprocal Rank Fusion.

    Each node scores ``sum(weight / (k + rank))`` over the lists it appears
    in (rank starting at 1). Only positions matter, not the original scores,
    which is what makes rankings from different retrievers comparable.

    Args:
        rankings: Ranked lists, best first.
        weights:  One weight per list (default 1.0 each).
        k:        Damping constant; 60 is the value from the original paper.

    Returns:
        Unique nodes, best fused score first, with ``score`` set to the
        fused score.

    Raises:
        ValueError: if ``weights`` and ``rankings`` differ in length.
    """
    weights = list(weights or [1.0] * len(rankings))
    if len(weights) != len(rankings):
        raise ValueError('weights and rankings must be the same length')
    fused: dict[str, float] = {}
    nodes: dict[str, NodeWithScore] = {}
    for ranking, weight in zip(rankings, weights):
        for rank, nws in enumerate(ranking):
            nid = nws.node.node_id
            fused[nid] = fused.get(nid, 0.0) + weight / (k + rank + 1)
            nodes.setdefault(nid, nws)

    ordered = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)
    return [NodeWithScore(node=nodes[nid].node, score=score)
            for nid, score in ordered]


def node_date(nws: NodeWithScore) -> date | None:
    """
    The node's ``date`` metadata as a ``date``, or None if missing or not ISO formatted.
    """
    raw = (nws.node.metadata or {}).get('date')
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


class DateAwarePostProcessor(BaseNodePostprocessor):
    """
    Push exams that already took place below upcoming ones.

    A node counts as past when its ``kind`` is 'exam' and its ``date`` is more
    than ``grace_days`` before ``today``. Its score is multiplied by
    ``past_penalty``. Does nothing when ``keep_past`` is True (the question asks
    about the past).
    """
    today: date = Field(default_factory=date.today)
    keep_past: bool = False
    grace_days: int = 1
    # How far a past exam falls, instead of being deleted. Low enough that a
    # future exam always outranks a past one, high enough that a past one still
    # reaches the reranker when it is the only thing there is.
    past_penalty: float = 0.3

    def _postprocess_nodes(self, nodes: list[NodeWithScore],
                           query_bundle: QueryBundle | None = None) -> list[NodeWithScore]:
        """
        Past exams are DEMOTED, not dropped.

        FIX: this used to `continue` past every exam node dated before the
        cutoff. A course whose exams have all been sat therefore retrieved
        nothing at all -- retrieve() returned an empty list and answer() sent
        the "δεν βρέθηκε" refusal. The system said the course does not exist
        when it meant the exam has already happened, which is a different and
        much worse answer: the student concludes the corpus is missing their
        course.

        Demoting keeps the passage available while guaranteeing that any
        upcoming exam outranks it.
        """
        if self.keep_past:
            return nodes

        cutoff = self.today - timedelta(days=self.grace_days)
        out: list[NodeWithScore] = []
        demoted = 0

        for nws in nodes:
            when = node_date(nws)
            is_past = ((nws.node.metadata or {}).get('kind') == 'exam'
                       and when is not None and when < cutoff)
            if is_past:
                demoted += 1
                score = nws.score if nws.score is not None else 0.0
                out.append(NodeWithScore(node=nws.node,
                                         score=score * self.past_penalty))
            else:
                out.append(nws)

        if demoted:
            log.debug("%d past exam(s) demoted, not dropped", demoted)

        out.sort(key=lambda h: h.score if h.score is not None else 0.0,
                 reverse=True)
        return out


def _semester_of(metadata: dict) -> int | None:
    """
    The semester a node is tagged with, whatever type the parser wrote.

    metadata_schema.normalize now coerces this to int at ingest, but nodes
    indexed before that fix still carry strings, and re-embedding the corpus is
    not something a filter should require in order to be correct.
    """
    raw = (metadata or {}).get('semester')
    if raw in (None, ''):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def apply_semester_filter(nodes: Iterable[NodeWithScore],
                          semesters: tuple[int, ...]) -> list[NodeWithScore]:
    """
    Drop nodes tagged with a semester the question did not ask for.

    Untagged nodes are KEPT -- most of the corpus has no semester and a
    question about the 7th semester still needs the regulations.
    """
    if not semesters:
        return list(nodes)
    wanted = set(semesters)
    out = []
    for n in nodes:
        value = _semester_of(n.node.metadata or {})
        if value is None or value in wanted:
            out.append(n)
    return out


# ---------------------------------------------------------------------------
# document / metadata scoping, applied BEFORE retrieval
#
# The `keep` predicate this replaces ran on the fused list, i.e. after every
# leg had already spent its slots on out-of-scope documents and after the
# POOL_SIZE cut. With one document selected out of many, the pool was full of
# nodes that were then thrown away and one or two survivors reached the
# reranker. The scope is now part of how each leg retrieves, so every slot in
# the pool is a candidate that was eligible to begin with.
# ---------------------------------------------------------------------------

def meta_matches(metadata: dict, where: dict | None) -> bool:
    """Exact-match metadata test, compared as casefolded strings."""
    if not where:
        return True
    metadata = metadata or {}
    for key, expected in where.items():
        if str(metadata.get(key, "")).casefold() != str(expected).casefold():
            return False
    return True


def scope_key(doc_ids: Sequence[str] | None, where: dict | None) -> str:
    """Cache key for one scope. Sorted, so key order cannot split the cache."""
    docs = ",".join(sorted(str(d) for d in doc_ids)) if doc_ids else "-"
    w = ",".join(f"{k}={where[k]}" for k in sorted(where)) if where else "-"
    return f"{docs}|{w}"


def _combine_and(*groups: MetadataFilters | None) -> MetadataFilters | None:
    """
    Combine several MetadataFilters into one AND group.

    An AND-composed group is flattened, because the meaning is identical and a
    flat list is what SimpleVectorStore accepts -- it raises outright on a
    nested MetadataFilters ("Nested MetadataFilters are not supported"), so an
    OR group cannot simply be appended here either.

    No caller passes an OR group today: HybridRetriever.vector sends the
    document scope alone. Kept as a guard so that adding one is a visible
    failure rather than a filter that silently means something else.
    """
    parts: list = []
    for group in groups:
        if group is None:
            continue
        if getattr(group, "condition", None) not in (None, FilterCondition.AND):
            raise ValueError(
                "_combine_and cannot flatten a non-AND group: flattening an OR "
                "rewrites 'a or b' as 'a and b', and this store rejects "
                "nesting. Express the alternatives as a post-fusion filter "
                "instead -- see apply_semester_filter."
            )
        parts.extend(group.filters)
    if not parts:
        return None
    return MetadataFilters(filters=parts, condition=FilterCondition.AND)


def scope_filters(doc_ids: Sequence[str] | None,
                  where: dict | None) -> MetadataFilters | None:
    """The scope as vector-store filters. None means 'no restriction'."""
    parts: list[MetadataFilter] = []
    if doc_ids:
        parts.append(MetadataFilter(
            key="source_document_id",
            value=sorted(str(d) for d in doc_ids),
            operator=FilterOperator.IN,
        ))
    for key, value in (where or {}).items():
        parts.append(MetadataFilter(key=key, value=str(value),
                                    operator=FilterOperator.EQ))
    if not parts:
        return None
    return MetadataFilters(filters=parts, condition=FilterCondition.AND)


def scope_nodes(nodes: Sequence, doc_ids: Sequence[str] | None,
                where: dict | None) -> list:
    """
    The same scope applied to a raw node list.

    BM25 has no vector store to push filters into, so the restriction has to
    happen on the corpus it is built from. Passing `filters=` to
    BM25Retriever.from_defaults instead raises ValueError when nothing matches
    -- which is how a scope with zero hits took down the whole request.
    """
    if not doc_ids and not where:
        return list(nodes)
    wanted = {str(d) for d in doc_ids} if doc_ids else None
    out = []
    for n in nodes:
        metadata = n.metadata or {}
        if wanted is not None and str(metadata.get("document_id")) not in wanted:
            continue
        if not meta_matches(metadata, where):
            continue
        out.append(n)
    return out


class HybridRetriever(BaseRetriever):
    """
    Dense + per-document BM25 + kind-pool retrieval, fused with RRF.

    Every leg is restricted to the same scope (selected ``doc_ids`` and an
    exact-match ``where`` filter) BEFORE retrieving. BM25 indexes, kind pools
    and vector retrievers are cached per scope and guarded by a lock, because
    multi-query retrieval calls one instance from several threads.
    """
    def __init__(self, index: VectorStoreIndex, nodes: list,
                 today: date | None = None,
                 weights: tuple[float, float, float] = (1., 1., 0.5),
                 callback_manager: CallbackManager | None = None,
                 rules=None):
        """
        Args:
            index:            Vector index over the corpus (dense leg).
            nodes:            Every corpus node; BM25 and kind pools are
                              built from these.
            today:            Reference date for date handling.
            weights:          RRF weights (vector, bm25, kind pool). The bm25
                              weight applies to each per-document list.
            callback_manager: LlamaIndex callbacks (tracing).
            rules:            Stored RetrievalConfig rules, compiled into a
                              RuleEngine against ``nodes``.
        """
        super().__init__(callback_manager=callback_manager)
        self.index = index
        self.all_nodes = nodes
        self.today = today or date.today()
        self.weights = weights
        # The stored RetrievalConfig ruleset, compiled against this corpus.
        from funcs.rag.rule_engine import RuleEngine
        self.rules = rules
        self.rule_engine = RuleEngine(rules, nodes)
        # All three caches are keyed by scope as well, because a BM25 index or
        # a kind pool built for one document selection is wrong for another.
        self.bm25_cache: dict[str, BM25Retriever | None] = {}
        self.kind_pools: dict[str, BM25Retriever | None] = {}
        self.vector_cache: dict[str, object] = {}
        # MultiQueryRetriever fans out across a ThreadPoolExecutor against this
        # one instance, and every cache below is check-then-populate. Without
        # the lock two threads build the same pool concurrently -- correct, but
        # paid for twice on every cold scope.
        self._cache_lock = threading.Lock()

    # -- construction of the three legs, all scope-aware ---------------------

    def make_bm25(self, nodes: list, top_k: int) -> BM25Retriever | None:
        """
        Build a BM25 index over an ALREADY-SCOPED node list.

        No `filters` argument any more. BM25Retriever.from_defaults raises
        ValueError('All nodes were filtered out by the metadata filters') when
        the filters match nothing, and it re-tokenises the corpus on every
        call -- once per variant per query, in this pipeline. Handing it a
        pre-filtered list and caching the result avoids both.
        """
        if not nodes:
            return None
        return BM25Retriever.from_defaults(
            nodes=nodes,
            similarity_top_k=max(1, min(top_k, len(nodes))),
            stemmer=Stemmer.Stemmer('greek'),
            language=list(GREEK_STOPWORDS),
        )

    def bm25_for(self, doc_ids: Sequence[str] | None = None,
                 where: dict | None = None) -> BM25Retriever | None:
        """
        The (cached) BM25 retriever for one scope.

        Returns None when no indexed node falls inside the scope.
        """
        key = scope_key(doc_ids, where)
        with self._cache_lock:
            if key not in self.bm25_cache:
                subset = scope_nodes(self.all_nodes, doc_ids, where)
                log.debug("[bm25] scope=%s nodes=%d/%d", key, len(subset),
                          len(self.all_nodes))
                if not subset:
                    # Worth a warning rather than a debug line: an empty
                    # subset means the selected documents are not in the
                    # index at all, which looks identical to a broken filter.
                    log.warning("[bm25] scope %s matches no indexed nodes", key)
                self.bm25_cache[key] = self.make_bm25(subset, settings.TOP_K_BM25)
            return self.bm25_cache[key]

    def kind_pool(self, kind: str, doc_ids: Sequence[str] | None = None,
                  where: dict | None = None) -> BM25Retriever | None:
        """
        The (cached) BM25 retriever over nodes of one ``kind`` in a scope.

        Returns None when fewer than 5 such nodes exist: a pool that small
        adds noise rather than recall.
        """
        key = f"{kind}|{scope_key(doc_ids, where)}"
        with self._cache_lock:
            if key not in self.kind_pools:
                subset = [
                    n for n in scope_nodes(self.all_nodes, doc_ids, where)
                    if (n.metadata or {}).get('kind') == kind
                ]
                log.debug("[kind_pool] %s nodes=%d", key, len(subset))
                self.kind_pools[key] = (
                    self.make_bm25(subset, min(settings.PER_SOURCE_K, len(subset)))
                    if len(subset) >= 5 else None
                )
            return self.kind_pools[key]

    def vector(self, hints: QueryHints, doc_ids: Sequence[str] | None = None,
               where: dict | None = None):
        """
        The dense leg, restricted to the scope.

        FIX: this used to end in `filters = MetadataFilters(...),` -- a trailing
        comma, so `filters` was a one-element TUPLE. And no caller ever passed
        doc_filters, so the dense leg ran unscoped over the whole corpus while
        only BM25 was filtered. Between them, the pool was mostly out-of-scope
        nodes and the post-hoc scoping cut it to almost nothing.
        """
        key = f"{hints.filter_key()}|{scope_key(doc_ids, where)}"
        with self._cache_lock:
            if key not in self.vector_cache:
                # SCOPE ONLY. The hints deliberately do not reach the store.
                #
                # A store-level filter EXCLUDES: `semester IN (7)` drops every
                # node that has no semester at all, which is most of the corpus
                # -- the regulations, the announcements, the study guide prose
                # a question about the 7th semester still needs. The same is
                # true of `date >= today` for every undated node.
                #
                # That is the opposite of what the hints are for.
                # apply_semester_filter keeps untagged nodes on purpose, and
                # DateAwarePostProcessor demotes rather than drops. Both run
                # after fusion, where they can be tolerant. Pushing an
                # exclusive copy of the same rule into the store undid both.
                #
                # The document scope is different in kind: a deselected
                # document must not occupy a slot, so it belongs here.
                filters = scope_filters(doc_ids, where)
                log.debug("[vector] scope=%s filters=%s", key, filters)
                self.vector_cache[key] = self.index.as_retriever(
                    similarity_top_k=settings.TOP_K_VECTOR, filters=filters
                )
            return self.vector_cache[key]

    # -- retrieval -----------------------------------------------------------

    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        """
        The abstract method BaseRetriever requires.

        `retrieve()` is the inherited concrete wrapper -- it opens a callback
        event, dispatches here, and closes the event. Overriding the wrapper
        instead left the abstract method unimplemented and the class
        uninstantiable.
        """
        hints = QueryHints.infer(query_bundle.query_str, self.today)
        return self.retrieve_with_hints(query_bundle, hints)

    def bm25_rankings(self, query_bundle: QueryBundle,
                      doc_ids: Sequence[str] | None = None,
                      where: dict | None = None) -> list[list[NodeWithScore]]:
        """
        One BM25 ranking PER DOCUMENT, not one over their union.

        A single pool lets the largest document take every slot. The study
        guide has roughly five times the chunks of the website, so a question
        whose answer is one webpage came back with twelve guide sections and
        no webpage at all. Ranking each document separately and letting RRF
        merge them gives every selected document a voice proportional to how
        well its own best passage matches, rather than to how many chunks it
        has.

        With no scope, or one document, this degenerates to the single pool it
        replaces.
        """
        if not doc_ids or len(doc_ids) == 1:
            pool = self.bm25_for(doc_ids, where)
            return [pool.retrieve(query_bundle)] if pool is not None else []

        # Each document gets the full TOP_K_BM25 rather than a share of it:
        # RRF scores by RANK within a list, so a short list is not penalised,
        # and truncating per document would just hide candidates from fusion.
        out: list[list[NodeWithScore]] = []
        for doc_id in sorted(str(d) for d in doc_ids):
            pool = self.bm25_for([doc_id], where)
            if pool is None:
                continue
            try:
                out.append(pool.retrieve(query_bundle))
            except Exception:
                log.exception("BM25 failed for document %s; skipping", doc_id)
        return out

    def retrieve_with_hints(self, query_bundle: QueryBundle, hints: QueryHints,
                            doc_ids: Sequence[str] | None = None,
                            where: dict | None = None) -> list[NodeWithScore]:
        """
        Retrieve, fuse, filter, truncate -- inside one document scope.

        `doc_ids` is the admin's selection intersected with the router's
        choice; `where` is the caller's exact-match metadata filter. Both are
        applied to the vector store, to the BM25 corpus and to the kind pools
        BEFORE anything is retrieved, so no out-of-scope node ever occupies a
        pool slot.
        """
        scope = scope_key(doc_ids, where)

        bm25_lists = self.bm25_rankings(query_bundle, doc_ids, where)
        if not bm25_lists:
            # An empty scope is a real state: nothing selected, or the index
            # holds a different generation of document_ids than the database
            # (a reingest mints a new Document.id). Returning [] beats raising
            # out of a ThreadPoolExecutor worker.
            log.warning("No indexed nodes for scope %s", scope)
            return []

        vector_hits = self.vector(hints, doc_ids, where).retrieve(query_bundle)

        kind_hits: list[NodeWithScore] = []
        for kind in hints.kinds:
            pool = self.kind_pool(kind, doc_ids, where)
            if pool is None:
                continue
            try:
                kind_hits.extend(pool.retrieve(query_bundle))
            except Exception:
                # A kind pool that fails on every query is a silent halving of
                # recall for that kind, so it is logged with its traceback.
                log.exception("kind pool %r failed on this query; skipping", kind)

        # weights is (vector, bm25, kind); the bm25 weight is shared out over
        # however many per-document lists there are, so splitting the pool
        # cannot quietly triple the lexical leg's influence over the dense one.
        w_vector, w_bm25, w_kind = self.weights
        rankings = [vector_hits, *bm25_lists, kind_hits]
        weights = ([w_vector]
                   + [w_bm25] * len(bm25_lists)
                   + [w_kind])

        log.debug("[retrieve] scope=%s q=%r vector=%d bm25=%s kind=%d",
                  scope, query_bundle.query_str[:60], len(vector_hits),
                  [len(b) for b in bm25_lists], len(kind_hits))

        fused = reciprocal_rank_fusion(rankings, weights=weights)
        n_fused = len(fused)

        fused = apply_semester_filter(fused, hints.semesters)
        n_semester = len(fused)

        fused = DateAwarePostProcessor(
            today=self.today, keep_past=hints.wants_past
        ).postprocess_nodes(fused, query_bundle)
        n_date = len(fused)

        # Identifier pins, facet nudges and sibling completion. After filtering
        # so a rule cannot resurrect an excluded node, before the POOL_SIZE cut
        # so a pinned chunk cannot be truncated away.
        fused = self.rule_engine.apply(query_bundle.query_str, fused)

        log.debug("[retrieve] fused=%d -> semester=%d -> date=%d -> rules=%d "
                  "-> pool=%d", n_fused, n_semester, n_date, len(fused),
                  min(len(fused), settings.POOL_SIZE))

        return fused[:settings.POOL_SIZE]


class RetrievalPipeline:
    """Hybrid retrieval followed by reranking: the single-query pipeline."""
    def __init__(self, retriever: HybridRetriever,
                 rerank_fn: Callable[[Sequence[NodeWithScore], str, int],
                                     list[NodeWithScore]],
                 top_n: int = 10):
        """
        Args:
            retriever: The HybridRetriever to use.
            rerank_fn: ``(nodes, query, top_n) -> nodes``, e.g. a cross-encoder.
            top_n:     Passages to keep after reranking.
        """
        self.retriever = retriever
        self.rerank_fn = rerank_fn
        self.top_n = top_n

    def retrieve(self, query: str, doc_ids: Sequence[str] | None = None,
                 where: dict | None = None) -> list[NodeWithScore]:
        """
        Retrieve and rerank for ``query`` inside a scope.

        Args:
            query:   The question.
            doc_ids: Documents allowed (None = all).
            where:   Exact-match metadata filter (None = none).

        Returns:
            The ``top_n`` best passages, best first.
        """
        started = time.perf_counter()
        bundle = QueryBundle(query)
        hints = QueryHints.infer(query, self.retriever.today)
        results = self.retriever.retrieve_with_hints(bundle, hints,
                                                     doc_ids=doc_ids, where=where)
        retrieved_at = time.perf_counter()
        reranked = self.rerank_fn(results, query, self.top_n)
        log.debug("retrieve %.2fs (%d nodes) + rerank %.2fs -> %d",
                  retrieved_at - started, len(results),
                  time.perf_counter() - retrieved_at, len(reranked))
        return reranked

    def retrieve_staged(self, query: str, doc_ids: Sequence[str] | None = None,
                        where: dict | None = None) -> dict[str, list[NodeWithScore]]:
        """
        Like ``retrieve`` but also returns the pool before reranking.

        Returns:
            ``{"fused": <pool sent to the reranker>, "reranked": <final>}``,
            useful to see what the reranker changed.
        """
        bundle = QueryBundle(query)
        hints = QueryHints.infer(query, self.retriever.today)
        fused = self.retriever.retrieve_with_hints(bundle, hints,
                                                   doc_ids=doc_ids, where=where)
        return {"fused": fused,
                "reranked": self.rerank_fn(list(fused), query, self.top_n)}


def build_pipeline(index: VectorStoreIndex, nodes: list, rerank_fn,
                   today: date | None = None, top_n: int = 10,
                   rules=None) -> RetrievalPipeline:
    """
    Convenience constructor for a RetrievalPipeline.

    ``rules`` (a RuleSet, optional) is passed to the HybridRetriever so its
    RuleEngine applies the stored retrieval rules. FIX: it used to be dropped,
    so a pipeline built here ignored every admin-configured rule.
    """
    return RetrievalPipeline(HybridRetriever(index, nodes, today, rules=rules),
                             rerank_fn, top_n)