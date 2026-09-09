from __future__ import annotations

import csv
import hashlib
import json
import logging
from pathlib import Path
from typing import Callable, Iterable, Sequence
from llama_index.core import VectorStoreIndex
from llama_index.core.schema import TextNode
from core.rag_architecture import HybridRetriever
from llama_index.core.schema import QueryBundle
from rag_eval.chunking import Chunk
from rag_eval.scoring import parse_gold

log = logging.getLogger(__name__)

FILTERABLE = ("kind", "semester", "date", "track", "course_code", "course",
              "course_norm", "academic_year", "source_file", "page", "part")

HIDE_FROM_LLM = ("content_hash", "start_index", "end_index",
                 "ctx_start", "ctx_end", "corpus_id")


def _owner(sections: Sequence, start: int):
    """Binary search for the section containing `start`."""
    lo, hi = 0, len(sections) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if sections[mid].end <= start:
            lo = mid + 1
        elif sections[mid].start > start:
            hi = mid - 1
        else:
            return sections[mid]
    return None


def chunks_to_nodes(chunks: Iterable[Chunk], corpus_text: dict[str, str],
                    sections: dict[str, list]) -> list:
    nodes = []
    for c in chunks:
        owner = _owner(sections[c.corpus_id], c.start)
        meta = {}
        if owner:
            meta = {k: v for k, v in (owner.meta or {}).items()
                    if k in FILTERABLE and v is not None}
            for attr in ("kind", "page"):
                if meta.get(attr) is None and getattr(owner, attr, None) is not None:
                    meta[attr] = getattr(owner, attr)
        meta.update({"corpus_id": c.corpus_id, "start_index": c.start,
                     "end_index": c.end, "ctx_start": c.ctx_start,
                     "ctx_end": c.ctx_end})
        if owner and owner.section:
            meta.setdefault("section", owner.section)

        body = corpus_text[c.corpus_id][c.ctx_start:c.ctx_end]
        meta["content_hash"] = hashlib.sha256(
            (c.embed_text + body).encode("utf-8")).hexdigest()[:32]

        nodes.append(TextNode(
            text=body,
            id_=f"{c.corpus_id}:{c.start}:{c.end}",
            metadata=meta,
            excluded_embed_metadata_keys=[k for k in meta
                                          if k not in ("section", "kind", "course")],
            excluded_llm_metadata_keys=list(HIDE_FROM_LLM),
        ))

    missing = sum(1 for n in nodes if "kind" not in n.metadata)
    if missing:
        log.warning("%d/%d nodes have no 'kind' — metadata filters will skip them",
                    missing, len(nodes))
    return nodes


def build_index(nodes: Sequence, embed_model):
    return VectorStoreIndex(list(nodes), embed_model=embed_model, show_progress=False)


def make_retriever_factory(use_hybrid: bool = False, rerank_fn=None):
    """Returns factory(index, nodes) -> retrieve(question, top_k) -> nodes.

    Vector-only by default. The sweep isolates chunking and embedding; turning
    on hybrid or reranking here changes three variables at once and the cells
    stop being comparable. Run the sweep vector-only, pick a cell, then measure
    what hybrid and reranking add on top of that cell.
    """
    def factory(index, nodes):
        if use_hybrid:
            hybrid = HybridRetriever(index, list(nodes))

            def retrieve(question: str, top_k: int):
                hits = hybrid.retrieve(QueryBundle(question))
                return rerank_fn(hits, question, top_k) if rerank_fn else hits[:top_k]
            return retrieve 

        def retrieve(question: str, top_k: int):
            hits = index.as_retriever(similarity_top_k=top_k).retrieve(question)
            return rerank_fn(hits, question, top_k) if rerank_fn else hits
        return retrieve
    return factory


def load_questions(answerable_csv: str | Path,
                   unanswerable_csv: str | Path | None = None) -> list[dict]:
    """Read generated questions into the shape run_cell expects."""
    out = []
    with open(answerable_csv, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out.append({
                "question": row["question"],
                "question_type": row.get("question_type", "single_hop"),
                "hops": int(row["hops"]) if row.get("hops") else None,
                "gold": parse_gold(row["references"]),
            })
    if unanswerable_csv and Path(unanswerable_csv).exists():
        with open(unanswerable_csv, encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                out.append({"question": row["question"],
                            "question_type": "unanswerable",
                            "hops": None, "gold": []})
    log.info("loaded %d questions", len(out))
    return out