"""
Process-local model registry.

Every model in the pipeline is loaded exactly once per process and reused.
This module is the only place that reads model-related settings, so switching
provider is a config change rather than a code change.

The public surface is fixed by its callers and must not drift:

    indexing.py  imports  complete, configure, embed_model, rerank
    warmup.py    calls    configure, embed_model, reranker

`configure()` must run before anything constructs a llama-index component:
several of them capture ``Settings.embed_model`` in their constructor, so an
index built before configuration silently embeds with the library default
(OpenAI ada) rather than the configured model. That is not an error, it is
just wrong -- and it does not surface until retrieval quality is bad.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from functools import lru_cache
from typing import Sequence, Iterator
from llama_index.core.llms import ChatMessage, MessageRole
from llama_index.core import Settings as LlamaSettings
from llama_index.llms.ollama import Ollama
from llama_index.core.llms import ChatMessage, MessageRole
from llama_index.core.postprocessor import SentenceTransformerRerank
from llama_index.core.schema import NodeWithScore, QueryBundle
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from llama_index.embeddings.openai import OpenAIEmbedding
from llama_index.llms.openai import OpenAI

from database.config.config import settings

log = logging.getLogger(__name__)

# Strips a ```json ... ``` fence from a model response before parsing.
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")

# The cross-encoder is not thread-safe for concurrent .postprocess_nodes()
# calls when we mutate top_n between them (see rerank()), and FastAPI runs
# sync route handlers in a threadpool, so two playground queries really can
# land here at once.
_rerank_lock = threading.Lock()

# e5 models are trained with asymmetric prefixes and lose a substantial amount
# of their published retrieval quality without them. Applied automatically
# rather than left to the caller, because forgetting them is silent: you get
# plausible embeddings that rank badly.
_E5_QUERY_PREFIX = "query: "
_E5_TEXT_PREFIX = "passage: "


def _is_e5(model_name: str) -> bool:
    return "e5" in model_name.lower()


@lru_cache(maxsize=1)
def embed_model():
    """The embedding model. One instance, loaded on first use."""
    provider = settings.EMBED_PROVIDER.lower()

    if provider == "openai":
        return OpenAIEmbedding(
            model=settings.EMBED_MODEL,
            api_key=settings.OPENAI_KEY,
        )

    if provider == "huggingface":
        kwargs: dict = {
            "model_name": settings.EMBED_MODEL,
            "trust_remote_code": True,
        }
        # HuggingFaceEmbedding reads the token from the environment; passing it
        # explicitly is not supported across all versions, so set it here.
        if settings.HF_TOKEN:
            os.environ.setdefault("HF_TOKEN", settings.HF_TOKEN)
            os.environ.setdefault("HUGGING_FACE_HUB_TOKEN", settings.HF_TOKEN)
        if _is_e5(settings.EMBED_MODEL):
            kwargs["query_instruction"] = _E5_QUERY_PREFIX
            kwargs["text_instruction"] = _E5_TEXT_PREFIX
            log.info("Applying e5 query/passage prefixes to %s", settings.EMBED_MODEL)
        return HuggingFaceEmbedding(**kwargs)

    raise ValueError(
        f"Unknown EMBED_PROVIDER: {settings.EMBED_PROVIDER!r} "
        "(expected 'openai' or 'huggingface')"
    )


@lru_cache(maxsize=1)
def reranker() -> SentenceTransformerRerank:
    """
    One cross-encoder for the process.

    Not cached per top_n. top_n arrives in the request body, so caching on it
    means a sequence of distinct values loads a fresh ~2GB model for each --
    there is one model, and top_n is a per-call parameter, not part of its
    identity. It is constructed with the pool size so that a single call can
    never be truncated below what rerank() was asked for.
    """
    return SentenceTransformerRerank(
        model=settings.RERANK_MODEL,
        top_n=max(settings.POOL_SIZE, settings.TOP_K),
    )


@lru_cache(maxsize=8)
def llm(temperature: float = 0.0):
    """
    The generation model, keyed by temperature.

    Only OpenAI is wired. The previous version had an `ollama` branch that
    returned the bare `ollama` module -- which has no .chat([ChatMessage])
    interface, so every call through it raised. An unknown provider now fails
    at startup with a readable message instead of at the first user query with
    an AttributeError.
    """
    provider = settings.LLM_PROVIDER.lower()
    if provider == "openai":
        return OpenAI(
            model=settings.LLM_MODEL,
            api_key=settings.OPENAI_KEY,
            temperature=temperature,
            max_retries=3,
        )
    if provider == "ollama":
        return Ollama(
            model = settings.LLM_MODEL,
            base_url = settings.OLLAMA_BASE_URL,
            temperature = temperature,
            request_timeout = settings.OLLAMA_TIMEOUT
        )
        
    raise ValueError(
        f"Unknown LLM_PROVIDER: {settings.LLM_PROVIDER!r} (expected 'openai')"
    )


def configure() -> None:
    """
    Publish the models onto llama-index's global Settings.

    Called first by warmup, and defensively by anything that builds an index.
    Idempotent.
    """
    LlamaSettings.embed_model = embed_model()
    LlamaSettings.llm = llm(0.0)
    log.info(
        "llama-index configured: embed=%s llm=%s",
        settings.EMBED_MODEL,
        settings.LLM_MODEL,
    )


def rerank(
    nodes: Sequence[NodeWithScore],
    query: str,
    top_n: int | None = None,
) -> list[NodeWithScore]:
    """
    Score `nodes` against `query` with the cross-encoder, best first.

    Returns at most `top_n` (default settings.TOP_K). An empty input short-
    circuits: SentenceTransformerRerank raises on an empty node list rather
    than returning one, and "nothing was retrieved" is a normal outcome for an
    out-of-corpus question, not an error.
    """
    if not nodes:
        return []

    limit = top_n or settings.TOP_K
    model = reranker()

    with _rerank_lock:
        # top_n is a truncation applied after scoring, so raising it here costs
        # nothing and lets one instance serve every request size.
        model.top_n = max(limit, len(nodes))
        scored = model.postprocess_nodes(
            list(nodes), query_bundle=QueryBundle(query)
        )

    return scored[:limit]

def rerank_fn(nodes: Sequence[NodeWithScore], query: str | QueryBundle,
              top_n: int | None = None) -> list[NodeWithScore]:
    """Cross-encoder rerank, returning at most `top_n` nodes.
 
    SentenceTransformerRerank is a postprocessor object, not a function —
    passing it straight into the sweep raises "'SentenceTransformerRerank'
    object is not callable" on every reranked cell.
 
    top_n is applied by slicing rather than by rebuilding the model: the
    cached reranker is constructed once with top_n=settings.TOP_K, and results
    come back sorted descending, so slicing is equivalent. Requests above
    TOP_K cannot be served and are clamped.
    """
    bundle = query if isinstance(query, QueryBundle) else QueryBundle(query)
    ranked = reranker().postprocess_nodes(list(nodes), query_bundle=bundle)
    if top_n is None:
        return ranked
    if top_n > settings.TOP_K:
        print(f"rerank top_n={top_n} clamped to TOP_K={settings.TOP_K}; "
              f"raise settings.TOP_K to widen the reranked output")
    return ranked[:top_n]

def complete(
    prompt: str,
    system: str | None = None,
    temperature: float = 0.0,
) -> str:
    """A single completion, returned as plain text."""
    messages = []
    if system:
        messages.append(ChatMessage(role=MessageRole.SYSTEM, content=system))
    messages.append(ChatMessage(role=MessageRole.USER, content=prompt))

    response = llm(temperature).chat(messages)
    return (response.message.content or "").strip()


def json_chat(system: str, user: str, temperature: float = 0.0) -> dict:
    """
    One system/user exchange, parsed as JSON.

    Raises ValueError on an empty response and json.JSONDecodeError on
    unparseable output. Both are retried by the query expander.
    """
    raw = complete(user, system=system, temperature=temperature)
    if not raw:
        raise ValueError("empty model response")
    return json.loads(_FENCE_RE.sub("", raw))


def warm() -> None:
    """Force every model to load. Used by the warmup stage."""
    configure()
    embed_model().get_text_embedding("ζέσταμα")
    reranker()
    
def stream_complete(
    prompt:str,
    system: str | None = None,
    temperature: float = 0.0
) -> Iterator[str]:
    
    messages = []
    if system: messages.append(ChatMessage(roel = MessageRole.SYSTEM, content=system))
    messages.append(ChatMessage(role = MessageRole.USER, content=prompt))
    
    for chunk in llm(temperature).stream_chat(messages):
        delta = getattr(chunk, 'delta', None)
        if delta: yield delta
        