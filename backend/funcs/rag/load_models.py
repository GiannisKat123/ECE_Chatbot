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
from llama_index.core.postprocessor import SentenceTransformerRerank
from llama_index.core.schema import NodeWithScore, QueryBundle
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from llama_index.embeddings.openai import OpenAIEmbedding
from llama_index.llms.openai import OpenAI
from llama_index.llms.openai_like import OpenAILike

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
    """True for E5 embedding models, which need 'query: ' / 'passage: ' prefixes."""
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
        return _ollama(temperature, json_mode= False)
    if provider == 'vllm':
        return _vllm(temperature, json_mode = False)
        
    raise ValueError(
        f"Unknown LLM_PROVIDER: {settings.LLM_PROVIDER!r} "
        "(expected 'openai' or 'ollama')"
    )
    
def _ollama(temperature: float, json_mode: bool):
    """
    Build the Ollama LLM client from settings (model, URL, timeout, context window, keep-alive).
    """
    kwargs: dict = {
        'model': settings.LLM_MODEL,
        'base_url': settings.OLLAMA_BASE_URL,
        'temperature': temperature,
        'request_timeout': settings.OLLAMA_TIMEOUT,
        'context_window': int(getattr(settings, "OLLAMA_CONTEXT_WINDOW", 8192)),
        'keep_alive': int(getattr(settings, "OLLAMA_KEEP_ALIVE", '30m')),
    }
    
    if json_mode: kwargs['json_mode'] = True
    
    thinking = getattr(settings, "OLLAMA_THINKING", None)
    if thinking is not None: kwargs['thinking'] = bool(thinking)

    return Ollama(**kwargs)

def _vllm_base_url():
    """The vLLM base URL from settings, normalised to end in '/v1'."""
    url = str(getattr(settings, "VLLM_BASE_URL", "http://127.0.0.1:8010/v1"))
    url = url.rstrip('/')
    return url if url.endswith('/v1') else url + '/v1'

def _vllm(temperature: float, json_mode: bool):
    """Build the client for a vLLM server (OpenAI-compatible API) from settings."""
    context_window = int(getattr(settings, "VLLM_CONTEXT_WINDOW", 32768))
    max_tokens = int(getattr(settings, "VLLM_MAX_TOKENS", 2048))
    additional: dict = {}
    
    extra_body: dict = {}
 
    if json_mode:
        additional["response_format"] = {"type": "json_object"}
 
    if not bool(getattr(settings, "VLLM_THINKING", False)):
        extra_body["chat_template_kwargs"] = {"enable_thinking": False}
 
    if extra_body:
        additional["extra_body"] = extra_body
 
    return OpenAILike(
        model=settings.LLM_MODEL,
        api_base=_vllm_base_url(),
        # vLLM requires a bearer token only when it was started with one. The
        # OpenAI client refuses to send no key at all, so an unauthenticated
        # server gets the conventional placeholder.
        api_key=str(getattr(settings, "VLLM_API_KEY", "") or "EMPTY"),
        is_chat_model=True,
        context_window=context_window,
        max_tokens=max_tokens,
        temperature=temperature,
        timeout=float(getattr(settings, "VLLM_TIMEOUT", 300.0)),
        max_retries=int(getattr(settings, "VLLM_MAX_RETRIES", 2)),
        additional_kwargs=additional,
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
    query: str | QueryBundle,
    top_n: int | None = None,
) -> list[NodeWithScore]:
    """
    Score `nodes` against `query` with the cross-encoder, best first.

    Returns at most `top_n` (default settings.TOP_K). An empty input short-
    circuits: SentenceTransformerRerank raises on an empty node list rather
    than returning one, and "nothing was retrieved" is a normal outcome for an
    out-of-corpus question, not an error.

    FIX: there used to be a second function, `rerank_fn`, doing the same job
    against the same cached model with three differences, every one of them a
    bug. It took no lock, so a query running through it could observe `top_n`
    mid-mutation from this function -- the race the lock was introduced to
    prevent. Its docstring claimed the cached reranker is built with
    top_n=settings.TOP_K when reranker() builds it with
    max(POOL_SIZE, TOP_K), so its "clamped to TOP_K" warning fired on request
    sizes that were in fact servable. And it printed that warning to stdout.
    One function now, accepting the str-or-QueryBundle argument that was
    rerank_fn's only real reason to exist.
    """
    if not nodes:
        return []

    limit = top_n or settings.TOP_K
    bundle = query if isinstance(query, QueryBundle) else QueryBundle(query)
    model = reranker()
    # FIX: these were print() calls on every rerank.
    log.debug("reranker device: %s", getattr(model, "device", "?"))

    with _rerank_lock:
        # top_n is a truncation applied after scoring, so raising it here costs
        # nothing and lets one instance serve every request size.
        model.top_n = max(limit, len(nodes))
        scored = model.postprocess_nodes(list(nodes), query_bundle=bundle)

    return scored[:limit]


# Kept so anything still importing the old name keeps working. Same function,
# same lock, same semantics.
rerank_fn = rerank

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


def _first_json_object(text: str) -> str | None:
    """
    The first balanced {...} in `text`, or None.

    Scanned rather than regexed because the object contains braces and quoted
    strings of its own. Quotes and escapes are tracked so a brace inside a
    string value cannot close the object early -- which matters here, where
    the values are Greek sentences.
    """
    start = text.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None


def json_chat(system: str, user: str, temperature: float = 0.0) -> dict:
    """
    One system/user exchange, parsed as JSON.

    Raises ValueError on an empty response, and json.JSONDecodeError on output
    that holds no parseable object. Every caller treats both as recoverable:
    the expander falls back to the original query, the router keeps every
    document, the relevance guard lets the question through.

    FIX: this parsed the whole response after stripping a ``` fence, so ANY
    text around the object failed -- a leading "Sure, here is the JSON:", a
    trailing explanation, a reasoning model's preamble. And the raw text was
    discarded, so the log showed a JSONDecodeError at a character offset with
    no way to see what the model had actually said. Now the object is located
    inside the response, and a failure logs what came back.
    """
    raw = complete(user, system=system, temperature=temperature)
    if not raw:
        raise ValueError("empty model response")

    stripped = _FENCE_RE.sub("", raw).strip()
    for candidate in (stripped, _first_json_object(stripped)):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
        # A bare list is a model answering the question without the wrapper
        # the prompt asked for. The callers all read a key, so wrapping it
        # here would guess which one; better to say what happened.
        log.warning("Model returned a %s, not an object: %.200s",
                    type(parsed).__name__, raw)
        break

    log.warning("Unparseable JSON from the model: %.400s", raw)
    raise json.JSONDecodeError("no JSON object in the model response", raw, 0)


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
    """
    Stream a completion from the configured LLM.

    Args:
        prompt:      User message.
        system:      Optional system message.
        temperature: Sampling temperature (0 = deterministic).

    Yields:
        Pieces of the answer text as they arrive.
    """
    
    messages = []
    # FIX: this said `roel=`. ChatMessage would have raised TypeError on the
    # first streamed request that carried a system prompt. Latent only because
    # indexing.stream_answer passes the prompt alone today.
    if system:
        messages.append(ChatMessage(role=MessageRole.SYSTEM, content=system))
    messages.append(ChatMessage(role=MessageRole.USER, content=prompt))
    
    for chunk in llm(temperature).stream_chat(messages):
        delta = getattr(chunk, 'delta', None)
        if delta: yield delta