"""Parameter grids: your chunker and embedding lists in the shapes the sweep wants.

Two conversions are needed and neither is cosmetic.

*Chunkers* are `split_text(text) -> list[str]`. The sweep wants strategies,
`(text, corpus_id, sections) -> list[Chunk]`. `make_split_prose` does that
conversion and confines each chunker to one record at a time.

*Embeddings* in your list are chromadb embedding functions, which VectorStoreIndex
cannot use — it needs a llama_index BaseEmbedding. They are rebuilt here.
KamradtChunker and ClusterChunker still want the chroma-style callable, so both
forms are provided and they are not interchangeable.
"""

from __future__ import annotations

import logging
from typing import Callable, Iterable, Mapping, Sequence

from rag_eval.chunking import make_small_to_parent, make_split_all, make_split_prose, structural

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Grids
# --------------------------------------------------------------------------

CHUNK_SIZES = (100, 200, 400, 600, 800, 1000)
OVERLAP_FRACS = (0.0, 0.10, 0.25)
SENTENCE_NS = (1, 2, 3, 5, 8)
SEMANTIC_SIZES = (100, 200, 400, 600, 800, 1000)

_SIZE_KW = ("chars_per_chunk", "tokens_per_chunk", "avg_chunk_size", "max_chunk_size",
            "sentences_per_chunk")


def with_overlaps(cls, size_kw: str, sizes: Sequence[int] = CHUNK_SIZES,
                  fracs: Sequence[float] = OVERLAP_FRACS) -> list:
    """One chunker per (size, overlap-fraction) pair.

    Duplicates are dropped: frac=0.0 and any frac that rounds to zero overlap
    produce the same chunker, and at size 100 two of the three fractions can
    collide once int() truncates.
    """
    seen, out = set(), []
    for size in sizes:
        for frac in fracs:
            overlap = int(size * frac)
            if overlap >= size:
                continue                       # would make split_text loop forever
            if (size, overlap) in seen:
                continue
            seen.add((size, overlap))
            out.append(cls(**{size_kw: size}, overlap=overlap))
    return out


def chunker_name(chunker) -> str:
    """Compact, unique label. `make_split_prose` needs an explicit name."""
    params = {k: v for k, v in sorted(vars(chunker).items())
              if isinstance(v, (int, float, str, bool)) and not k.startswith("_")}
    size = next((params.pop(k) for k in _SIZE_KW if k in params), None)
    overlap = params.pop("overlap", None)
    bits = [str(size)] if size is not None else []
    if overlap:
        bits.append(f"ov{overlap}")
    bits += [f"{k}={v}" for k, v in params.items() if k not in ("encoding_model",)]
    return f"{type(chunker).__name__.replace('Chunker', '')}_{'_'.join(bits)}"


def strategies_from(chunkers: Iterable, wrap: Callable = make_split_prose,
                    suffix: str = "") -> list:
    """Wrap a list of chunkers into sweep strategies with unique names."""
    return [wrap(c, chunker_name(c) + suffix) for c in chunkers]


def build_chunkers(include_semantic: bool = False, include_llm: bool = False,
                   openai_key: str | None = None) -> list:
    """Your grid, minus the parts that cost money or are known broken.

    Semantic and LLM chunkers are opt-in because they embed or call an LLM at
    *chunking* time, once per corpus per cell — a cost the deterministic
    chunkers do not have. KamradtChunker in particular still has the batching
    bug where `calculate_cosine_distances` overwrites its batch slice with the
    full sentence list, so its distances are wrong above 500 sentences; fix
    that before trusting any score it produces.
    """
    from chunkers import (CharacterChunker, RecursiveCharacterChunker, ResTokenChunker,
                          SentenceChunker, TokenChunker)

    out = [SentenceChunker(n) for n in SENTENCE_NS]
    out += with_overlaps(CharacterChunker, "chars_per_chunk")
    out += with_overlaps(TokenChunker, "tokens_per_chunk")
    out += with_overlaps(RecursiveCharacterChunker, "chars_per_chunk")
    out += with_overlaps(ResTokenChunker, "tokens_per_chunk")

    if include_semantic:
        from chunkers import ClusterChunker, KamradtChunker
        out += [KamradtChunker(avg_chunk_size=s,
                               embedding_model="intfloat/multilingual-e5-large-instruct")
                for s in SEMANTIC_SIZES]
        out += [ClusterChunker(max_chunk_size=s,
                               embedding_model="paraphrase-multilingual-mpnet-base-v2")
                for s in SEMANTIC_SIZES]
    if include_llm:
        from chunkers import LLMSemanticChunker
        out += [LLMSemanticChunker(model_type="openai", llm_model="gpt-4o-mini",
                                   api_key=openai_key)]
    return out


def default_strategies(chunkers: Sequence | None = None, **kwargs) -> list:
    """structural baseline + one prose strategy per chunker + two controls."""
    chunkers = list(chunkers if chunkers is not None else build_chunkers(**kwargs))
    strategies = [structural] + strategies_from(chunkers)
    # Controls: does confining chunkers to records matter, and does a
    # child/parent split help? Both use one mid-sized chunker so the control
    # is a single extra cell rather than another full grid.
    mid = next((c for c in chunkers if getattr(c, "chars_per_chunk", None) == 400), None)
    if mid is not None:
        strategies.append(make_split_all(mid, chunker_name(mid) + "_all"))
        strategies.append(make_small_to_parent(mid, chunker_name(mid) + "_s2p"))
    return strategies


# --------------------------------------------------------------------------
# Embeddings
# --------------------------------------------------------------------------

EMBED_MODELS = {
    "bge-m3": ("hf", "BAAI/bge-m3", True),
    "e5-large": ("hf", "intfloat/multilingual-e5-large", False),
    "nomic-v2-moe": ("hf", "nomic-ai/nomic-embed-text-v2-moe", True),
    "gte-multilingual": ("hf", "Alibaba-NLP/gte-multilingual-base", True),
    "openai-3-large": ("openai", "text-embedding-3-large", False),
}


def embedding_models(names: Sequence[str] | None = None,
                     openai_key: str | None = None) -> dict[str, object]:
    """llama_index embeddings, keyed by short name.

    Chroma's SentenceTransformerEmbeddingFunction is not a BaseEmbedding and
    VectorStoreIndex will reject it, so these are rebuilt rather than reused.

    Note e5 models expect "query: " / "passage: " prefixes to reach their
    published quality; without them e5-large is measurably handicapped against
    bge-m3 and gte, which need no prefix. HuggingFaceEmbedding takes
    query_instruction / text_instruction for exactly this.
    """
    from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    from llama_index.embeddings.openai import OpenAIEmbedding

    out = {}
    for name in (names or EMBED_MODELS):
        kind, model, trust = EMBED_MODELS[name]
        if kind == "openai":
            out[name] = OpenAIEmbedding(model=model, api_key=openai_key)
        else:
            kw = {}
            if model.startswith("intfloat/multilingual-e5"):
                kw = {"query_instruction": "query: ", "text_instruction": "passage: "}
            out[name] = HuggingFaceEmbedding(model_name=model,
                                             trust_remote_code=trust, **kw)
    return out


def chroma_embedding(model_name: str, trust_remote_code: bool = False):
    """The chroma-style callable KamradtChunker and ClusterChunker expect."""
    from chromadb.utils import embedding_functions
    return embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name, trust_remote_code=trust_remote_code)


# --------------------------------------------------------------------------
# Grid reduction
# --------------------------------------------------------------------------

def strategy_fingerprint(strategy, corpora_text: Mapping[str, str],
                         sections: Mapping[str, list], sample: int = 3) -> tuple:
    """Hash of the chunk boundaries a strategy actually produces."""
    import hashlib
    h = hashlib.sha256()
    for cid in list(corpora_text)[:sample]:
        for c in strategy(corpora_text[cid], cid, sections[cid]):
            h.update(f"{c.start}:{c.end}:{c.ctx_start}:{c.ctx_end};".encode())
    return h.hexdigest()[:16]


def dedupe_strategies(strategies: Sequence, corpora_text: Mapping[str, str],
                      sections: Mapping[str, list], sample: int = 3) -> list:
    """Drop strategies that produce identical chunks on this corpus.

    This corpus is mostly short records — median section ~290 characters — and
    a prose-confined chunker whose size exceeds its section returns that section
    whole. So every size at or above roughly 600 collapses onto `structural` for
    most records, and large swathes of a size/overlap grid become the same cell.
    Running them anyway costs a full index build each to re-derive a number you
    already have.
    """
    seen: dict[tuple, str] = {}
    kept, dropped = [], []
    for s in strategies:
        fp = strategy_fingerprint(s, corpora_text, sections, sample)
        name = getattr(s, "name", repr(s))
        if fp in seen:
            dropped.append((name, seen[fp]))
            continue
        seen[fp] = name
        kept.append(s)
    if dropped:
        log.info("dropped %d/%d duplicate strategies", len(dropped), len(strategies))
        for name, same_as in dropped[:10]:
            log.debug("  %s == %s", name, same_as)
    return kept