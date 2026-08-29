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
from llama_index.core.vector_stores import FilterCondition, FilterOperator, MetadataFilter, MetadataFilters
from llama_index.retrievers.bm25 import BM25Retriever
from database.config.config import settings
from doc_parsing.greek_stopwords import GREEK_STOPWORDS
from funcs.rag.normalize import norm_text
import time

_ORDINAL = r"\s*(?:[ΟO][ΥY]?|[ΗH][ΣS]?)?\s*"
_SEMESTER_RE = re.compile(r"(\d{1,2})" + _ORDINAL + r"ΕΞΑΜΗΝ")
_YEAR_RE = re.compile(r"(\d{1,2})" + _ORDINAL + r"ΕΤ(?:ΟΣ|ΟΥΣ|ΗΣ|Η)")
 
_KIND_HINTS = {
    "exam": ("ΕΞΕΤΑΣ", "ΠΟΤΕ", "ΗΜΕΡΟΜΗΝΙΑ", "ΑΙΘΟΥΣΑ", "ΩΡΑ", "ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣ"),
    "staff": ("ΚΑΘΗΓΗΤ", "ΔΙΔΑΣΚ", "EMAIL", "ΤΗΛΕΦΩΝΟ", "ΓΡΑΦΕΙΟ", "ΩΡΕΣ ΣΥΝΕΡΓΑΣΙΑΣ"),
    # "ΠΟΥ ΘΑ ΜΑΘΩ", "ΣΕ ΠΟΙΟ ΜΑΘΗΜΑ ΜΑΘΑΙΝΩ ΓΙΑ X" -- a question about a TOPIC,
    # looking for the course that covers it. These matched none of the original
    # needles, so they never reached the course_syllabus pool and were answered
    # from whichever passage happened to mention the term. That is how "πού θα
    # μάθω για τον αλγόριθμο Viterbi" and "γέφυρα Schering" both named the wrong
    # course while the right syllabus sat in the corpus unretrieved.
    "course_syllabus": ("ΥΛΗ", "ΠΕΡΙΕΧΟΜΕΝΟ", "ΤΙ ΔΙΔΑΣΚΕΤΑΙ", "ΣΥΛΛΑΒΟΥΣ",
                        "ΠΟΥ ΘΑ ΜΑΘΩ", "ΣΕ ΠΟΙΟ ΜΑΘΗΜΑ", "ΜΑΘΑΙΝΩ",
                        "ΔΙΔΑΣΚΕΤΑΙ", "ΚΑΛΥΠΤΕΤΑΙ", "ΠΕΡΙΛΑΜΒΑΝΕΤΑΙ",
                        "ΘΕΜΑΤΙΚΕΣ", "ΕΝΟΤΗΤΕΣ"),
    "curriculum_row": ("ECTS", "ΠΙΣΤΩΤΙΚΕΣ", "ΚΑΤΕΥΘΥΝΣΗ", "ΠΡΟΓΡΑΜΜΑ ΣΠΟΥΔΩΝ"),
}
 
_FUTURE_WORDS = ("ΕΠΟΜΕΝ", "ΥΠΟΛΟΙΠ", "ΑΠΟ ΣΗΜΕΡΑ", "ΜΕΤΑ ΤΙΣ", "ΕΠΕΡΧΟΜΕΝ")
_PAST_WORDS = ("ΠΕΡΣΙ", "ΠΕΡΥΣΙ", "ΠΑΛΑΙΟΤΕΡ", "ΠΡΟΗΓΟΥΜΕΝ", "ΠΕΡΑΣΜΕΝ")
 
@dataclass(frozen=True)
class QueryHints:
    semesters: tuple[int, ...] = ()
    kinds: tuple[str, ...] = ()
    after_date: date | None = None
    wants_past: bool = False
    
    @classmethod
    def infer(cls, query:str, today: date | None = None) -> "QueryHints":
        upper = norm_text(query)
        today = today or date.today()
        semesters: set[int] = {int(m.group(1)) for m in _SEMESTER_RE.finditer(upper)}
        for m in _YEAR_RE.finditer(upper):
            year = int(m.group(1))
            semesters.update({2 * year - 1, 2 * year})
        wants_past = any(w in upper for w in _PAST_WORDS)
        return cls(
            semesters = tuple(sorted(s for s in semesters if 1 <= s <= 12)),
            kinds = tuple(k for k, needles in _KIND_HINTS.items() if any(n in upper for n in needles)),
            after_date = today if (any(w in upper for w in _FUTURE_WORDS) and not wants_past) else None,
            wants_past = wants_past
        )
        
    def to_filters(self) -> MetadataFilters | None:
        parts: list[MetadataFilter] = []
        if self.semesters:
            parts.append(MetadataFilter(key = 'semester', value = list(self.semesters), operator = FilterOperator.IN))
        if self.after_date is not None:
            parts.append(MetadataFilter(key='date', value = self.after_date.isoformat(), operator=FilterOperator.GTE))
        if not parts: return None
        return MetadataFilters(filters = parts, condition=FilterCondition.AND)
    
    def filter_key(self) -> str: return f"{self.semesters}|{self.after_date}"
    
def reciprocal_rank_fusion(rankings: Sequence[Sequence[NodeWithScore]], weights: Sequence[float] | None = None, k: int =60) -> list[NodeWithScore]:
    weights = list(weights or [1.0] * len(rankings))
    if len(weights) != len(rankings): raise ValueError('weights and rankings must be the same length')
    fused: dict[str, float] = {}
    nodes: dict[str, NodeWithScore] = {}
    for ranking, weight in zip(rankings, weights):
        for rank, nws in enumerate(ranking):
            nid = nws.node.node_id
            fused[nid] = fused.get(nid, 0.0) + weight / (k + rank + 1)
            nodes.setdefault(nid, nws)
                
    ordered = sorted(fused.items(), key = lambda kv: kv[1], reverse = True)
    return [NodeWithScore(node = nodes[nid].node, score = score) for nid, score in ordered]

def node_date(nws: NodeWithScore) -> date | None:
    raw = (nws.node.metadata or {}).get('date')
    if not raw: return None
    try: return date.fromisoformat(str(raw))
    except (TypeError, ValueError): return None
    
class DateAwarePostProcessor(BaseNodePostprocessor):
    today: date = Field(default_factory=date.today)
    keep_past: bool = False
    grace_days: int = 1
    
    def _postprocess_nodes(self, nodes: list[NodeWithScore], query_bundle: QueryBundle | None = None) -> list[NodeWithScore]:
        if self.keep_past: return nodes
        cutoff = self.today - timedelta(days = self.grace_days)
        out = []
        for nws in nodes:
            when = node_date(nws)
            if (nws.node.metadata or {}).get('kind') == 'exam' and when and when < cutoff: continue
            out.append(nws)
        return out
    
def apply_semester_filter(nodes: Iterable[NodeWithScore], semesters: tuple[int, ...]) -> list[NodeWithScore]:
    if not semesters: return list(nodes)
    return [n for n in nodes if (n.node.metadata or {}).get('semester') in (None, *semesters)]

class HybridRetriever(BaseRetriever):
    def __init__(self, index:VectorStoreIndex, nodes: list, today: date | None = None,
                 weights: tuple[float, float, float] = (1., 1., 0.5), callback_manager: CallbackManager | None = None):
        super().__init__(callback_manager=callback_manager)
        self.index = index
        self.all_nodes = nodes
        self.today = today or date.today()
        self.weights = weights
        self.kind_pools: dict[str, BM25Retriever | None] = {}
        self.vector_cache: dict[str, object] = {}
        # MultiQueryRetriever fans out across a ThreadPoolExecutor against
        # this one instance, and both lazy caches below are check-then-
        # populate. Without the lock two threads build the same BM25 pool
        # concurrently -- correct, but paid for twice on every cold kind.
        self._cache_lock = threading.Lock()
        self.bm25 = self.make_bm25(nodes, settings.TOP_K_BM25)
        
    def make_bm25(self, nodes: list, top_k: int) -> BM25Retriever:
        return BM25Retriever.from_defaults(
            nodes = nodes, similarity_top_k = top_k, stemmer=Stemmer.Stemmer('greek'), language=list(GREEK_STOPWORDS)
        )
    
    def kind_pool(self, kind:str) -> BM25Retriever | None:
        with self._cache_lock:
            if kind not in self.kind_pools:
                subset = [n for n in self.all_nodes if (n.metadata or {}).get('kind') == kind]
                self.kind_pools[kind] = (
                self.make_bm25(subset, min(settings.PER_SOURCE_K, len(subset)))
                if len(subset) >= 5 else None
            )
            return self.kind_pools[kind]
    
    def vector(self, hints: QueryHints):
        key = hints.filter_key()
        with self._cache_lock:
            if key not in self.vector_cache:
                self.vector_cache[key] = self.index.as_retriever(
                    similarity_top_k=settings.TOP_K_VECTOR, filters=hints.to_filters()
                )
            return self.vector_cache[key]
    
    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        """
        The abstract method BaseRetriever requires.

        This was previously written as `retrieve`, which is the *concrete*
        wrapper on BaseRetriever -- it opens a callback event, dispatches to
        `_retrieve`, and closes the event. Overriding the wrapper left the
        abstract method unimplemented, so the class could not be instantiated
        at all, and it also skipped the callback bookkeeping that llama-index
        uses for tracing.

        `retrieve()` is inherited and still the method to call from outside;
        it accepts a bare string as well as a QueryBundle.
        """
        hints = QueryHints.infer(query_bundle.query_str, self.today)
        return self.retrieve_with_hints(query_bundle, hints)
    
    def retrieve_with_hints(self, query_bundle: QueryBundle, hints: QueryHints) -> list[NodeWithScore]:
        vector_hits = self.vector(hints).retrieve(query_bundle)
        bm25_hits = self.bm25.retrieve(query_bundle)
        kind_hits: list[NodeWithScore] = []
        for kind in hints.kinds:
            pool = self.kind_pool(kind)
            if pool is None: continue
            try:
                kind_hits.extend(pool.retrieve(query_bundle))
            except Exception: print("kind pool %r failed on this query; skipping", kind)
        fused = reciprocal_rank_fusion([vector_hits, bm25_hits, kind_hits], weights = self.weights)
        fused = apply_semester_filter(fused, hints.semesters)
        fused = DateAwarePostProcessor(today = self.today, keep_past=hints.wants_past).postprocess_nodes(fused, query_bundle)
        
        print(f"Number of nodes retrieved: {len(fused)}")
        
        return fused[:settings.POOL_SIZE]
    
class RetrievalPipeline:
    def __init__(self, retriever: HybridRetriever, rerank_fn: Callable[[Sequence[NodeWithScore], str, int], list[NodeWithScore]], top_n:int = 10):
        self.retriever = retriever
        self.rerank_fn = rerank_fn
        self.top_n = top_n
        
    def retrieve(self, query:str) -> list[NodeWithScore]:
        retriever_time_start = time.perf_counter()
        results = self.retriever.retrieve(QueryBundle(query))
        retriever_time_end = time.perf_counter()
        print("Retriever time needed: ",{retriever_time_end - retriever_time_start})
        
        reranker_time_start = time.perf_counter()
        reranked = self.rerank_fn(results, query, self.top_n)
        reranker_time_end = time.perf_counter()
        print("Reranker time needed: ",{reranker_time_end - reranker_time_start})
                
        return reranked 
    
    def retrieve_staged(self, query:str) -> dict[str, list[NodeWithScore]]:
        fused = self.retriever.retrieve(QueryBundle(query))
        return {"fused": fused, "reranked": self.rerank_fn(list(fused), query, self.top_n)}
    
def build_pipeline(index: VectorStoreIndex, nodes: list, rerank_fn, today: date | None = None, top_n: int = 10) -> RetrievalPipeline:
    return RetrievalPipeline(HybridRetriever(index, nodes, today), rerank_fn, top_n)