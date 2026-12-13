"""
Multi-query retrieval on top of the hybrid retriever.

A single phrasing of a question can miss passages that use different words.
This module asks the LLM for a few paraphrases, runs hybrid retrieval for the
original and each paraphrase in parallel, fuses all the rankings with RRF
(the original weighted higher), and reranks against the ORIGINAL question.

Three configurations, chosen by ``build_pipeline``:

* no ``chat`` function      -> single-query hybrid retrieval;
* with ``chat``             -> ``MultiQueryRetriever`` (paraphrase + fuse);
* ``use_langgraph=True``    -> the same steps as a LangGraph state machine
                               (``build_graph``) that skips expansion for
                               precise questions and retries once with relaxed
                               semester/date hints when results are thin.
"""
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Callable, Sequence

from llama_index.core.schema import NodeWithScore, QueryBundle
from typing_extensions import NotRequired, TypedDict

from core.rag_architecture import (HybridRetriever, QueryHints,
                                   reciprocal_rank_fusion, scope_key)
from funcs import identifiers

# langgraph is imported inside build_graph, not here. Only RETRIEVAL_MODE
# 'graph' needs it, and a module-scope import made it a hard dependency of
# plain multi-query retrieval too.

log = logging.getLogger(__name__)

# (system_prompt, user_prompt) -> parsed JSON dict returned by the LLM.
ChatFn = Callable[[str, str], dict]
# (nodes, query, top_n) -> best top_n nodes; usually the cross-encoder.
RerankFn = Callable[[Sequence[NodeWithScore], str, int], list[NodeWithScore]]

# Prompts for query expansion (Greek). The system prompt tells the model to
# keep every number, semester, year, course code and course name exactly, to
# reword rather than change the meaning, to include one formal/administrative
# phrasing, and to answer only with JSON: {"queries": ["...", "..."]}.
EXPAND_SYSTEM = """Είσαι βοηθός αναζήτησης για ιστότοπο ελληνικού πανεπιστημιακού τμήματος.
Δίνεται μια ερώτηση φοιτητή. Γράψε εναλλακτικές διατυπώσεις που θα βοηθούσαν
την ανάκτηση εγγράφων.

Κανόνες:
- Διατήρησε ΑΚΡΙΒΩΣ κάθε αριθμό, εξάμηνο, έτος, κωδικό ή όνομα μαθήματος.
- Άλλαξε τη διατύπωση και τους όρους, όχι το νόημα.
- Μία διατύπωση να χρησιμοποιεί επίσημη/διοικητική ορολογία.
- Απάντησε ΜΟΝΟ με JSON: {"queries": ["...", "..."]}"""

EXPAND_USER = """Ερώτηση: {query}
Δώσε {n} εναλλακτικές διατυπώσεις."""


class LLMQueryExpander:
    """Generates paraphrases of a question with the LLM."""
    def __init__(self, chat: ChatFn, n_variants: int = 3, max_chars: int = 300):
        """
        Args:
            chat:       LLM call, see ``ChatFn``.
            n_variants: Paraphrases to request by default.
            max_chars:  Each query is cut to this length.
        """
        self.chat = chat
        self.n_variants = n_variants
        self.max_chars = max_chars

    def expand(self, query: str, n: int | None = None) -> list[str]:
        """
        Return the original question followed by up to ``n`` paraphrases.

        Never raises: if the LLM call fails, the result is ``[query]`` and
        retrieval simply runs without paraphrases.
        """
        n = n or self.n_variants
        try:
            out = self.chat(EXPAND_SYSTEM, EXPAND_USER.format(query=query, n=n))
            raw = out.get('queries') or []
        except Exception:
            # Expansion is an optimisation. Losing it degrades recall;
            # raising here would lose the query.
            log.warning("Query expansion failed; using the original only",
                        exc_info=True)
            return [query]

        log.debug("Expanded %r -> %s", query, raw)
        return dedupe_queries([query, *raw], self.max_chars)[: n + 1]


def dedupe_queries(queries: Sequence[Any], max_chars: int = 300) -> list[str]:
    """
    Clean a list of queries: drop non-strings and empties, collapse
    whitespace, cut to ``max_chars``, and remove duplicates (ignoring case and
    trailing punctuation). Order is preserved.
    """
    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        if not isinstance(q, str):
            continue
        q = ' '.join(q.split())[:max_chars]
        if not q:
            continue
        key = q.casefold().strip(" ;?.!·")
        if key in seen:
            continue
        seen.add(key)
        out.append(q)
    return out


def should_expand(query: str, hints: QueryHints, min_words: int = 4) -> bool:
    """
    Decide whether paraphrasing is worth an LLM call.

    Skipped when the question already names both a semester and a record
    kind (it is precise enough). Otherwise expand if it has at least
    ``min_words`` words or no record kind was recognised.
    """
    if hints.semesters and hints.kinds:
        return False
    return len(query.split()) >= min_words or not hints.kinds


@dataclass
class MultiQueryResult:
    """
    Outcome of a multi-query retrieval.

    Attributes:
        query:    The original question.
        variants: Queries actually searched (original first).
        fused:    RRF-fused pool before reranking.
        reranked: Final passages after reranking.
        expanded: True if paraphrases were used.
        widened:  True if hints were relaxed for a retry (graph mode only).
    """
    query: str
    variants: list[str]
    fused: list[NodeWithScore]
    reranked: list[NodeWithScore]
    expanded: bool
    widened: bool = False


class MultiQueryRetriever:
    """Retrieve for each variant, fuse all result lists by RRF.

    The original query is weighted above its paraphrases. Without that, three
    generated variants outvote the thing the user actually asked -- a paraphrase
    that subtly drifts gets the same say as the real query.

    Every variant shares one scope (`doc_ids` + `where`), which is pushed into
    the retriever rather than applied to its output. See
    HybridRetriever.retrieve_with_hints.
    """

    def __init__(self, retriever: HybridRetriever, rerank_fn: RerankFn,
                 expander: LLMQueryExpander | None = None, top_n: int = 5,
                 original_weight: float = 1.0, variant_weight: float = 0.6,
                 max_workers: int = 4):
        """
        Args:
            retriever:       Shared HybridRetriever.
            rerank_fn:       Reranker, see ``RerankFn``.
            expander:        Paraphrase generator; None disables expansion.
            top_n:           Passages to keep after reranking.
            original_weight: RRF weight of the original question's ranking.
            variant_weight:  RRF weight of each paraphrase's ranking.
            max_workers:     Threads used to retrieve variants in parallel.
        """
        self.retriever = retriever
        self.rerank_fn = rerank_fn
        self.expander = expander
        self.top_n = top_n
        self.original_weight = original_weight
        self.variant_weight = variant_weight
        self.max_workers = max_workers

    def _fan_out(self, variants: Sequence[str], hints: QueryHints,
                 doc_ids: Sequence[str] | None = None,
                 where: dict | None = None) -> list[list[NodeWithScore]]:
        """One retrieval per variant, in parallel, all sharing hints and scope."""
        def run(q: str) -> list[NodeWithScore]:
            """Retrieve for one query variant, with the shared hints and scope."""
            # Folded per variant, not once on the original. The expander
            # generates new Greek text, so a paraphrase can reintroduce a
            # course code in Greek capitals that the caller already folded out
            # -- and the exact-match leg would miss it.
            
            return self.retriever.retrieve_with_hints(
                QueryBundle(identifiers.fold(q)), hints,
                doc_ids=doc_ids, where=where,
            )

        if len(variants) == 1:
            return [run(variants[0])]
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(run, variants))

    def retrieve(self, query: str, hints: QueryHints | None = None,
                 force_expand: bool | None = None,
                 allowed_docs: dict | None = None,
                 where: dict | None = None) -> MultiQueryResult:
        """
        Paraphrase (if useful), retrieve for every variant, fuse, rerank.

        Args:
            query:        The question.
            hints:        Precomputed QueryHints (inferred if None).
            force_expand: True/False overrides ``should_expand``.
            allowed_docs: Document ids in scope (any iterable of ids; only
                          the keys are used if a dict is passed).
            where:        Exact-match metadata filter.
        """
        # `allowed_docs: dict = {}` was a shared mutable default -- anything
        # mutating it would leak into every later call on every instance.
        hints = hints or QueryHints.infer(query, self.retriever.today)
        doc_ids = list(allowed_docs or ())

        started = time.perf_counter()
        expand = (force_expand if force_expand is not None
                  else self.expander is not None and should_expand(query, hints))
        variants = self.expander.expand(query) if expand else [query]

        log.debug("[multi_query] scope=%s variants=%s",
                  scope_key(doc_ids, where), variants)

        rankings = self._fan_out(variants, hints, doc_ids, where)

        # FIX: this was `for node in rankings: print(node.metadata, node.score)`
        # -- rankings is a list OF LISTS, so it raised AttributeError the
        # moment retrieval stopped failing earlier.
        # Titles and ids only. Printing the whole metadata dict for every
        # node buried the one number that matters -- how many DISTINCT
        # documents survived -- under several screens of output per query.
        if log.isEnabledFor(logging.DEBUG):
            for i, ranking in enumerate(rankings):
                log.debug("[multi_query] variant %d: %d nodes -> %s", i,
                          len(ranking),
                          [(n.node.metadata or {}).get("title") for n in ranking[:8]])
        total = sum(len(r) for r in rankings)

        weights = ([self.original_weight]
                   + [self.variant_weight] * (len(variants) - 1))
        fused = reciprocal_rank_fusion(rankings, weights=weights)

        # The distribution across documents is the thing worth watching: a
        # fused list that is 90% one document means the per-document BM25
        # split is not doing its job.
        if log.isEnabledFor(logging.DEBUG):
            spread: dict[str, int] = {}
            for nws in fused:
                name = (nws.node.metadata or {}).get("document_name") or "?"
                spread[name] = spread.get(name, 0) + 1
            log.debug("[multi_query] total=%d fused=%d by document=%s",
                      total, len(fused), spread)

        retrieved_at = time.perf_counter()
        reranked = self.rerank_fn(fused, query, self.top_n)

        # FIX: this was a print() handed log-style %-arguments, so it emitted
        # the literal format string followed by a tuple of numbers.
        log.info("multi_query: %d variants, retrieve %.2fs -> %d fused, "
                 "rerank %.2fs -> %d",
                 len(variants), retrieved_at - started, len(fused),
                 time.perf_counter() - retrieved_at, len(reranked))

        return MultiQueryResult(
            query=query, variants=variants, fused=fused,
            reranked=reranked,
            expanded=len(variants) > 1,
        )


# --------------------------------------------------------------------------
# LangGraph orchestration (optional)
# --------------------------------------------------------------------------

class RetrievalState(TypedDict):
    """Graph state. Declared at module level, not inside build_graph.

    LangGraph resolves the annotations with get_type_hints against the
    defining module's globals; a TypedDict nested in a function combined with
    `from __future__ import annotations` leaves NotRequired unresolvable.
    """
    query: str
    hints: NotRequired[QueryHints]
    variants: NotRequired[list[str]]
    fused: NotRequired[list[NodeWithScore]]
    reranked: NotRequired[list[NodeWithScore]]
    attempt: NotRequired[int]
    expanded: NotRequired[bool]
    widened: NotRequired[bool]
    # The scope travels through the graph, so widening a hint cannot widen the
    # document selection along with it.
    doc_ids: NotRequired[list[str]]
    where: NotRequired[dict]


def widen(hints: QueryHints) -> QueryHints:
    """Relax hard constraints for a second attempt.

    Semester and date filters are the usual reason a query returns nothing:
    the answer exists but is tagged with a different semester, or has no date
    metadata at all. Document kind is kept -- it steers ranking rather than
    excluding, so relaxing it buys little and costs precision. The document
    scope is never widened: it is the admin's explicit selection.
    """
    return replace(hints, semesters=(), after_date=None)


def build_graph(retriever: HybridRetriever, rerank_fn: RerankFn,
                expander: LLMQueryExpander | None = None, top_n: int = 5,
                min_results: int = 3, max_attempts: int = 2):
    """Compile the retrieval pipeline as a LangGraph state machine.

    Graph shape:

        START -> infer -> (expand?) -> retrieve -> rerank -> (widen?) -> END
                             |                                  |
                             +-> retrieve                       +-> retrieve

    The two conditional edges are the reason to use a graph here rather than a
    function: expansion is skipped for precise queries, and a thin result set
    re-enters retrieval with relaxed filters. Both are decisions about control
    flow that depend on runtime state.

    Returns a compiled graph; invoke with
    {"query": "...", "doc_ids": [...], "where": {...}}.
    """
    # Imported here, not at module scope: only RETRIEVAL_MODE='graph' needs
    # langgraph, and a top-level import made it a hard dependency of plain
    # multi-query retrieval as well.
    from langgraph.graph import END, START, StateGraph

    mq = MultiQueryRetriever(retriever, rerank_fn, expander, top_n)

    def infer_node(state: RetrievalState) -> dict:
        """Graph step: infer hints and initialise the state."""
        return {"hints": QueryHints.infer(state["query"], retriever.today),
                "attempt": 0, "expanded": False, "widened": False,
                "variants": [state["query"]],
                "doc_ids": list(state.get("doc_ids") or []),
                "where": state.get("where") or {}}

    def expand_node(state: RetrievalState) -> dict:
        """Graph step: generate paraphrases."""
        variants = expander.expand(state["query"])
        return {"variants": variants, "expanded": len(variants) > 1}

    def retrieve_node(state: RetrievalState) -> dict:
        """Graph step: retrieve for every variant and fuse with RRF."""
        rankings = mq._fan_out(state["variants"], state["hints"],
                               state.get("doc_ids") or None,
                               state.get("where") or None)
        weights = ([mq.original_weight]
                   + [mq.variant_weight] * (len(state["variants"]) - 1))
        return {"fused": reciprocal_rank_fusion(rankings, weights=weights),
                "attempt": state.get("attempt", 0) + 1}

    def rerank_node(state: RetrievalState) -> dict:
        """Graph step: rerank the fused pool against the original question."""
        return {"reranked": rerank_fn(state["fused"], state["query"], top_n)}

    def widen_node(state: RetrievalState) -> dict:
        """Graph step: drop semester/date hints before a retry."""
        return {"hints": widen(state["hints"]), "widened": True}

    def route_expand(state: RetrievalState) -> str:
        """Branch: 'expand' if paraphrasing is enabled and useful, else 'retrieve'."""
        if expander is None or getattr(expander, "n_variants", 0) <= 0:
            return "retrieve"
        if not should_expand(state["query"], state["hints"]):
            return "retrieve"
        return "expand"

    def route_sufficient(state: RetrievalState) -> str:
        """
        Branch after rerank: 'widen' to retry with relaxed hints when too few
        results came back and there is something to relax; otherwise 'done'.
        """
        enough = len(state.get("reranked") or []) >= min_results
        if enough or state.get("widened") or state["attempt"] >= max_attempts:
            return "done"
        if not (state["hints"].semesters or state["hints"].after_date):
            return "done"          # nothing left to relax
        return "widen"

    g = StateGraph(RetrievalState)
    g.add_node("infer", infer_node)
    g.add_node("expand", expand_node)
    g.add_node("retrieve", retrieve_node)
    g.add_node("rerank", rerank_node)
    g.add_node("widen", widen_node)

    g.add_edge(START, "infer")
    g.add_conditional_edges("infer", route_expand,
                            {"expand": "expand", "retrieve": "retrieve"})
    g.add_edge("expand", "retrieve")
    g.add_edge("retrieve", "rerank")
    g.add_conditional_edges("rerank", route_sufficient,
                            {"widen": "widen", "done": END})
    g.add_edge("widen", "retrieve")
    return g.compile()


def build_pipeline(retriever: HybridRetriever, rerank_fn: RerankFn,
                   chat: ChatFn | None = None, top_n: int = 10,
                   n_variants: int = 3, use_langgraph: bool = False):
    """One entry point for all three configurations.

    chat=None            -> single-query hybrid retrieval
    chat=fn              -> multi-query with RRF over variants
    use_langgraph=True   -> same, plus conditional expansion and widen-on-thin
    """
    expander = LLMQueryExpander(chat, n_variants) if chat and n_variants > 0 else None
    if use_langgraph:
        return build_graph(retriever, rerank_fn, expander, top_n)
    return MultiQueryRetriever(retriever, rerank_fn, expander, top_n)