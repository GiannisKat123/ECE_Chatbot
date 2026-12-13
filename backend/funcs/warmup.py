"""
Model warm-up at startup and the readiness state behind ``/health/ready``.

``start()`` loads the global LlamaIndex settings, the embedding model, the
reranker and the corpus index, one named stage at a time, and records the
result of each stage in ``_state``. ``status()`` returns that state, which
the readiness probe reports (503 until every stage succeeded).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from database.config.config import settings

log = logging.getLogger(__name__)

_state: dict[str, Any] = {
    "ready": False,
    "started_at": None,
    "finished_at": None,
    "stages": {},
}
_lock = threading.Lock()


def _stage(name: str, work: Callable[[], Any]) -> bool:
    """Run one warmup step, recording how it went."""
    started = time.monotonic()
    try:
        work()
    except Exception as exc:
        elapsed = time.monotonic() - started
        log.exception("Warmup stage %r failed after %.1fs", name, elapsed)
        _state["stages"][name] = {
            "ok": False, "seconds": round(elapsed, 1), "error": str(exc),
        }
        return False

    elapsed = time.monotonic() - started
    log.info("Warmup stage %r ready in %.1fs", name, elapsed)
    _state["stages"][name] = {"ok": True, "seconds": round(elapsed, 1)}
    return True


def _warm() -> None:
    """Run every warm-up stage in order and mark the service ready when all succeed."""
    from funcs.rag import store
    from funcs.rag import load_models as models

    log.info("Warming models and index")

    # llama-index's global Settings first: several components read it in their
    # constructors, so anything built before this resolves the wrong defaults.
    results = [_stage("settings", models.configure)]

    # An actual embedding call, not just construction. HuggingFaceEmbedding
    # defers the download until first use, so constructing it proves nothing.
    results.append(
        _stage("embeddings", lambda: models.embed_model().get_text_embedding("ζέσταμα"))
    )

    # The cross-encoder is the slow one -- roughly 2GB for bge-reranker-v2-m3.
    results.append(_stage("reranker", models.reranker))

    # Reads the corpus index off disk into memory. On an empty corpus this
    # builds an empty index, which is cheap and correct.
    results.append(_stage("index", store.vector_index))

    _state["finished_at"] = time.time()

    # FIX: this was `_state["ready"] = True` unconditionally -- _stage returned
    # a bool that nothing looked at. If the embedding model failed to download,
    # /health/ready answered 200 and the load balancer routed traffic to an
    # instance that 500s on every query, which is the exact failure the
    # endpoint exists to prevent. Readiness now means every stage succeeded.
    _state["ready"] = all(results)

    total = _state["finished_at"] - _state["started_at"]
    failed = [n for n, s in _state["stages"].items() if not s["ok"]]
    if failed:
        log.error(
            "Warmup finished in %.1fs with failures: %s -- the service will "
            "report NOT ready until it is restarted successfully",
            total, ", ".join(failed),
        )
    else:
        log.info("Warmup finished in %.1fs", total)


def start(blocking: bool | None = None) -> None:
    """
    Kick off warmup. Safe to call more than once; only the first runs.

    `blocking` defaults to settings.WARMUP_BLOCKING, or False if unset --
    development is the common case and a blocked reload is painful.
    """
    if blocking is None:
        blocking = bool(getattr(settings, "WARMUP_BLOCKING", False))

    with _lock:
        if _state["started_at"] is not None:
            return
        _state["started_at"] = time.time()

    if blocking:
        _warm()
        return

    thread = threading.Thread(target=_warm, name="warmup", daemon=True)
    thread.start()


def status() -> dict:
    """What /health/ready reports."""
    out = {
        "ready": _state["ready"],
        "stages": dict(_state["stages"]),
    }
    if _state["started_at"]:
        end = _state["finished_at"] or time.time()
        out["seconds"] = round(end - _state["started_at"], 1)
        # Distinguishes "still loading" from "finished, but broken". Without
        # it both look identical to whoever is reading the endpoint at 3am.
        out["finished"] = _state["finished_at"] is not None
    return out