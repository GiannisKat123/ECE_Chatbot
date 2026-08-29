import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from typing import Callable, Sequence, Any
from llama_index.core.schema import NodeWithScore, QueryBundle
from typing_extensions import NotRequired, TypedDict
from core.rag_architecture import HybridRetriever, QueryHints, reciprocal_rank_fusion
from funcs import identifiers
import time
# langgraph is imported inside build_graph, not here. Only RETRIEVAL_MODE
# 'graph' needs it, and a module-scope import made it a hard dependency of
# plain multi-query retrieval too.

log = logging.getLogger(__name__)

ChatFn = Callable[[str, str], dict]
RerankFn = Callable[[Sequence[NodeWithScore], str, int], list[NodeWithScore]]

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
    def __init__(self, chat: ChatFn, n_variants: int = 3, max_chars: int = 300):
        self.chat = chat
        self.n_variants = n_variants
        self.max_chars = max_chars
        
    def expand(self, query:str, n: int | None = None) -> list[str]:
        n = n or self.n_variants
        try:
            out = self.chat(EXPAND_SYSTEM, EXPAND_USER.format(query=query, n=n))
            raw = out.get('queries') or []
        except Exception:
            # Expansion is an optimisation. Losing it degrades recall;
            # raising here would lose the query.
            print("Query expansion failed; using the original only")
            return [query]
        
        print("Created questions:", raw)

        return dedupe_queries([query, *raw], self.max_chars)[: n + 1]
    
def dedupe_queries(queries: Sequence[Any], max_chars: int = 300) -> list[str]:
    seen:set[str] = set()
    out: list[str] = []
    for q in queries:
        if not isinstance(q, str): continue
        q = ' '.join(q.split())[:max_chars]
        if not q: continue
        key = q.casefold().strip(" ;?.!·")
        if key in seen: continue
        seen.add(key)
        out.append(q)
    print("Deduped", out)
    return out

def should_expand(query:str, hints: QueryHints, min_words: int = 4) -> bool:
    if hints.semesters and hints.kinds: return False
    return len(query.split()) >= min_words or not hints.kinds

@dataclass
class MultiQueryResult:
    query:str
    variants: list[str]
    fused: list[NodeWithScore]
    reranked: list[NodeWithScore]
    expanded: bool 
    widened: bool = False
    
class MultiQueryRetriever:
    """Retrieve for each variant, fuse all result lists by RRF.
 
    The original query is weighted above its paraphrases. Without that, three
    generated variants outvote the thing the user actually asked — a paraphrase
    that subtly drifts gets the same say as the real query.
    """
 
    def __init__(self, retriever: HybridRetriever, rerank_fn: RerankFn,
                 expander: LLMQueryExpander | None = None, top_n: int = 5,
                 original_weight: float = 1.0, variant_weight: float = 0.6,
                 max_workers: int = 4):
        self.retriever = retriever
        self.rerank_fn = rerank_fn
        self.expander = expander
        self.top_n = top_n
        self.original_weight = original_weight
        self.variant_weight = variant_weight
        self.max_workers = max_workers
 
    def _fan_out(self, variants: Sequence[str],
                 hints: QueryHints) -> list[list[NodeWithScore]]:
        """One retrieval per variant, in parallel, all sharing the same hints."""
        def run(q: str) -> list[NodeWithScore]:
            # Folded per variant, not once on the original. The expander
            # generates new Greek text, so a paraphrase can reintroduce a
            # course code in Greek capitals that the caller already folded
            # out -- and the exact-match leg would miss it.
            return self.retriever.retrieve_with_hints(
                QueryBundle(identifiers.fold(q)), hints
            )
 
        if len(variants) == 1:
            return [run(variants[0])]
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(run, variants))
 
    def retrieve(self, query: str, hints: QueryHints | None = None,
                 force_expand: bool | None = None) -> MultiQueryResult:
        hints = hints or QueryHints.infer(query, self.retriever.today)

        retriever_time_start = time.perf_counter()
        expand = (force_expand if force_expand is not None
                  else self.expander is not None and should_expand(query, hints))
        variants = self.expander.expand(query) if expand else [query]
        
        print("Variants", variants)
 
        rankings = self._fan_out(variants, hints)
        weights = [self.original_weight] + [self.variant_weight] * (len(variants) - 1)
        fused = reciprocal_rank_fusion(rankings, weights=weights)
        retriever_time_end = time.perf_counter()
        print("Retriever time needed: ",{retriever_time_end - retriever_time_start})
        print(f"Number of nodes retrieved: {len(fused)}")
        
        reranker_time_start = time.perf_counter()
        reranked = self.rerank_fn(fused, query, self.top_n)
        reranker_time_end = time.perf_counter()
        print("Reranker time needed: ",{reranker_time_end - reranker_time_start})
                    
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
 
 
def widen(hints: QueryHints) -> QueryHints:
    """Relax hard constraints for a second attempt.
 
    Semester and date filters are the usual reason a query returns nothing:
    the answer exists but is tagged with a different semester, or has no date
    metadata at all. Document kind is kept — it steers ranking rather than
    excluding, so relaxing it buys little and costs precision.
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
 
    Returns a compiled graph; invoke with {"query": "..."}.
    """
    # Imported here, not at module scope: only RETRIEVAL_MODE='graph' needs
    # langgraph, and a top-level import made it a hard dependency of plain
    # multi-query retrieval as well.
    from langgraph.graph import END, START, StateGraph

    mq = MultiQueryRetriever(retriever, rerank_fn, expander, top_n)
 
    def infer_node(state: RetrievalState) -> dict:
        return {"hints": QueryHints.infer(state["query"], retriever.today),
                "attempt": 0, "expanded": False, "widened": False,
                "variants": [state["query"]]}
 
    def expand_node(state: RetrievalState) -> dict:
        variants = expander.expand(state["query"])
        return {"variants": variants, "expanded": len(variants) > 1}
 
    def retrieve_node(state: RetrievalState) -> dict:
        rankings = mq._fan_out(state["variants"], state["hints"])
        weights = ([mq.original_weight]
                   + [mq.variant_weight] * (len(state["variants"]) - 1))
        return {"fused": reciprocal_rank_fusion(rankings, weights=weights),
                "attempt": state.get("attempt", 0) + 1}
 
    def rerank_node(state: RetrievalState) -> dict:
        return {"reranked": rerank_fn(state["fused"], state["query"], top_n)}
 
    def widen_node(state: RetrievalState) -> dict:
        return {"hints": widen(state["hints"]), "widened": True}
 
    def route_expand(state: RetrievalState) -> str:
        if expander is None or getattr(expander, "n_variants", 0) <= 0:
            return "retrieve"
        if not should_expand(state["query"], state["hints"]):
            return "retrieve"
        return "expand"
 
    def route_sufficient(state: RetrievalState) -> str:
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