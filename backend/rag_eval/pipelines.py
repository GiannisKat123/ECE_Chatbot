"""Retrieval configurations as a third sweep axis.

The first two axes (embedding model, chunking strategy) decide what is in the
index. This one decides how it is queried: vector only, hybrid, reranked,
multi-query, or the LangGraph loop with widen-on-thin.

Keeping it a separate axis matters because the index does not depend on it. All
six configurations below read the same index, so a cell's index is built once
and every pipeline is evaluated against it — otherwise a 2x6x6 sweep would pay
for 72 index builds instead of 12.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Sequence

log = logging.getLogger(__name__)

RerankFn = Callable[[Sequence, str, int], list]


def identity_rerank(nodes: Sequence, query: str, top_n: int) -> list:
    """Pass-through, for configurations that fuse but do not rerank.

    MultiQueryRetriever always calls a rerank function; this lets multi-query
    be measured without the cross-encoder, so the two effects stay separable.
    """
    return list(nodes)[:top_n]


class CachedExpander:
    """Wraps LLMQueryExpander so each question is expanded exactly once.

    Two reasons, and the second is the important one:

    1. Cost. Without it, every cell of the sweep re-expands every question, so
       expansion is paid for once per cell instead of once per question.
    2. Comparability. Expansion is a sampled LLM call. Re-running it per cell
       gives each cell a slightly different question set, and pipeline
       differences then include expansion noise. Caching pins the variants so
       the only thing varying across cells is what the sweep is measuring.
    """

    def __init__(self, expander, cache: dict[str, list[str]] | None = None):
        self.expander = expander
        self.cache = cache if cache is not None else {}
        self.n_variants = getattr(expander, "n_variants", 3)

    def expand(self, query: str, n: int | None = None) -> list[str]:
        if query not in self.cache:
            self.cache[query] = self.expander.expand(query, n)
        return list(self.cache[query])

    def warm(self, queries: Sequence[str]) -> None:
        """Pre-expand the whole question set before the sweep starts.

        Front-loads the LLM cost into one visible stage instead of scattering
        it through the first cell, and surfaces expansion failures before any
        indexing time has been spent.
        """
        for i, q in enumerate(queries, 1):
            self.expand(q)
            if i % 25 == 0:
                log.info("expanded %d/%d questions", i, len(queries))


@dataclass(frozen=True)
class PipelineSpec:
    """One retrieval configuration.

    `pool_size` is the number of candidates handed to the reranker. Reranked
    configurations retrieve wide and cut narrow; un-reranked ones retrieve
    exactly top_k. Giving both the same pool would either starve the reranker
    of anything to fix or credit the baseline with recall it would never
    return in production.
    """
    name: str
    hybrid: bool = False
    rerank: bool = False
    multi_query: bool = False
    langgraph: bool = False
    pool_size: int = 30

    def __post_init__(self):
        if self.langgraph and not self.multi_query:
            raise ValueError(f"{self.name}: langgraph path requires multi_query")


DEFAULT_PIPELINES: tuple[PipelineSpec, ...] = (
    PipelineSpec("vector",                 hybrid=False, rerank=False),
    PipelineSpec("vector+rerank",          hybrid=False, rerank=True),
    PipelineSpec("hybrid",                 hybrid=True,  rerank=False),
    PipelineSpec("hybrid+rerank",          hybrid=True,  rerank=True),
    PipelineSpec("hybrid+mq+rerank",       hybrid=True,  rerank=True, multi_query=True),
    PipelineSpec("hybrid+mq+graph",        hybrid=True,  rerank=True, multi_query=True,
                 langgraph=True),
)


def default_pipelines(include_multi_query: bool = True) -> list[PipelineSpec]:
    """The six configurations, or the four that cost no LLM calls."""
    return [p for p in DEFAULT_PIPELINES
            if include_multi_query or not p.multi_query]


# --------------------------------------------------------------------------
# Factories
# --------------------------------------------------------------------------

def make_factory(spec: PipelineSpec, rerank_fn: RerankFn | None = None,
                 expander=None, today=None) -> Callable:
    """PipelineSpec -> factory(index, nodes) -> retrieve(question, top_k) -> nodes.

    The returned retriever always yields NodeWithScore objects so the scorer
    can read start_index/end_index off them regardless of configuration.
    """
    if spec.rerank and rerank_fn is None:
        raise ValueError(f"{spec.name}: rerank=True but no rerank_fn given")
    if spec.multi_query and expander is None:
        raise ValueError(f"{spec.name}: multi_query=True but no expander given")

    effective_rerank = rerank_fn if spec.rerank else identity_rerank

    def factory(index, nodes):
        if not spec.hybrid:
            return _vector_retriever(index, spec, effective_rerank)

        hybrid = _hybrid_for(index, nodes, today)

        if not spec.multi_query:
            return _hybrid_retriever(hybrid, spec, effective_rerank)
        if spec.langgraph:
            return _graph_retriever(hybrid, spec, effective_rerank, expander)
        return _multi_query_retriever(hybrid, spec, effective_rerank, expander)

    factory.spec = spec
    return factory


_HYBRID_CACHE: dict[tuple[int, int], object] = {}


def _hybrid_for(index, nodes, today):
    """One HybridRetriever per (index, nodes), reused across hybrid pipelines.

    Constructing it builds a BM25 index over every node. Four hybrid
    configurations run against the same index in a cell, so without this the
    same BM25 index is built four times per cell — pure repetition of the most
    expensive part of constructing the retriever.

    Keyed on object identity: a new cell brings a new index object, so the
    cache misses exactly when it should.
    """
    key = (id(index), id(nodes))
    if key not in _HYBRID_CACHE:
        from core.rag_architecture import HybridRetriever
        _HYBRID_CACHE.clear()          # only ever one cell in flight
        _HYBRID_CACHE[key] = HybridRetriever(index, list(nodes), today=today)
    return _HYBRID_CACHE[key]


def _vector_retriever(index, spec: PipelineSpec, rerank_fn: RerankFn):
    def retrieve(question: str, top_k: int):
        pool = spec.pool_size if spec.rerank else top_k
        hits = index.as_retriever(similarity_top_k=pool).retrieve(question)
        return rerank_fn(hits, question, top_k)
    return retrieve


def _hybrid_retriever(hybrid, spec: PipelineSpec, rerank_fn: RerankFn):
    """Hybrid retrieval, with the candidate pool sized for the reranker.

    hybrid.retrieve() cuts to settings.top_k_final internally, so calling it
    and then reranking hands the cross-encoder a pool already narrowed to 8
    while the vector pipelines rerank 30. retrieve_with_hints takes an explicit
    limit precisely so the two are comparable.
    """
    from core.rag_architecture import QueryHints
    from llama_index.core.schema import QueryBundle

    def retrieve(question: str, top_k: int):
        bundle = QueryBundle(question)
        hints = QueryHints.infer(question, hybrid.today)
        pool = spec.pool_size if spec.rerank else top_k
        hits = hybrid.retrieve_with_hints(bundle, hints, pool)
        return rerank_fn(hits, question, top_k)
    return retrieve


def _multi_query_retriever(hybrid, spec: PipelineSpec, rerank_fn: RerankFn, expander):
    from core.multi_query_rag_architecture import MultiQueryRetriever

    mq = MultiQueryRetriever(hybrid, rerank_fn, expander, top_n=spec.pool_size)
    # Each variant retrieves the full pool before fusion; leaving it at
    # top_k_final would mean fusing four thin lists and calling it a wide pool.
    mq.pool_size = spec.pool_size

    def retrieve(question: str, top_k: int):
        # top_n is set to the pool at construction; the final cut to top_k
        # happens here so one MultiQueryRetriever serves any top_k.
        return mq.retrieve(question).reranked[:top_k]
    return retrieve


def _graph_retriever(hybrid, spec: PipelineSpec, rerank_fn: RerankFn, expander):
    from core.multi_query_rag_architecture import build_graph

    app = build_graph(hybrid, rerank_fn, expander, top_n=spec.pool_size)

    def retrieve(question: str, top_k: int):
        state = app.invoke({"query": question})
        return (state.get("reranked") or [])[:top_k]
    return retrieve


def build_expander(chat, n_variants: int = 3, cache: dict | None = None):
    """LLMQueryExpander wrapped in the cache. None when chat is None."""
    if chat is None:
        return None
    from core.multi_query_rag_architecture import LLMQueryExpander
    return CachedExpander(LLMQueryExpander(chat, n_variants), cache)