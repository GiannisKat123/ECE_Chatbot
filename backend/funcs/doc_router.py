"""
Choose which documents a question could be answered from, before retrieving.

Retrieval already scopes to the documents an admin selected -- see
`indexing._allowed_documents`. That is a standing preference, the same for every
question. This narrows it PER QUESTION, using the description each document was
uploaded with.

WHY THIS IS WORTH A MODEL CALL
------------------------------
The corpus holds documents that answer disjoint questions: an exam timetable, a
study guide, a staff directory, a scrape of the department site. A question
about office hours has no business retrieving from the exam timetable, but BM25
finds the professor's surname there and the cross-encoder happily scores it,
because the passage really is about that person. The wrong document does not
look wrong at the passage level -- only at the document level, which is where
the description lives.

Metadata filters cannot express this. `kind` and `semester` are properties of a
chunk; "which document is this question about" is a judgement over free text,
and free text is what an LLM is for.

FAILING OPEN IS THE WHOLE DESIGN
--------------------------------
Every failure path returns None, meaning "no opinion, keep all documents".
A router that wrongly EXCLUDES the right document produces a confident "δεν
βρέθηκε" with no trace of why, and the passage that would have answered was
never retrieved. That is the worst outcome this codebase can produce and we have
hit it repeatedly by other means. A router that wrongly INCLUDES one costs a
little precision, which the cross-encoder then mostly undoes.

So: no descriptions, one document, an unparseable reply, a model error, an empty
selection, or a selection naming nothing real -> None.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

log = logging.getLogger(__name__)

# Routing is skipped entirely below this many documents: with two or three there
# is nothing to gain and a mistake costs everything.
MIN_DOCUMENTS = 3

# A description longer than this is truncated for the prompt. The point is to
# recognise a document, not to read it.
MAX_DESCRIPTION_CHARS = 300

# The decision depends on the question and the document catalogue, both of which
# change rarely relative to query volume.
CACHE_SECONDS = 300
_cache: dict[tuple, tuple[float, set[str] | None]] = {}
_lock = threading.Lock()


# The router prompts live in the database and are edited from the dashboard.
# They are fetched on FIRST USE rather than at import, which fixes two problems
# that were in the same two lines:
#
#   * `funcs` imports this module, and this module imported `get_prompt` from
#     funcs at module level -- so importing funcs ran a half-initialised
#     doc_router that reached back into a half-initialised funcs. Moving the
#     import inside a function breaks the loop: by the time anyone routes a
#     question, funcs has finished importing.
#
#   * `get_prompt` is @transactional. Calling it at module level opened a
#     database session while the module was still being imported, before the
#     app had started one.
#
# Cached after the first fetch, which is what the module-level constants gave
# us. invalidate() clears it, so an edited prompt now takes effect without a
# restart -- which the constants could not do.
_prompts: tuple[str, str] | None = None


def _router_prompts() -> tuple[str, str] | None:
    """
    The (system, user) templates, fetched once and cached.

    Returns None when either is missing. It used to do
    `get_prompt(...).context` unguarded: get_prompt returns None for an
    unknown type, so an install that had never saved the router prompts
    raised AttributeError on every question. choose() caught it and failed
    open, so routing was off and the only evidence was a traceback per query.
    Not configured is a normal state, not an error.
    """
    global _prompts
    if _prompts is None:
        # `funcs.funcs`, NOT `funcs`. `funcs` is the package this module lives
        # in; get_prompt is defined in the module funcs/funcs.py inside it, and
        # the package does not re-export it. Importing from the package gives
        # "cannot import name 'get_prompt' from 'funcs' (unknown location)".
        from funcs.funcs import get_prompt

        system = get_prompt(prompt_type="router_system")
        user = get_prompt(prompt_type="router_user")
        if system is None or user is None:
            log.info("Router prompts are not configured; skipping the router")
            return None
        _prompts = (system.context, user.context)
    return _prompts


def _catalogue(documents: list[dict]) -> str:
    """
    Format the candidate documents as a numbered list for the routing prompt.

    Each line holds the document name and its description, cut to
    ``MAX_DESCRIPTION_CHARS`` at a word boundary.
    """
    lines = []
    for i, doc in enumerate(documents, start=1):
        description = (doc.get("description") or "").strip()
        if len(description) > MAX_DESCRIPTION_CHARS:
            description = description[:MAX_DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"
        # The name is included as well as the description: a description can be
        # vague where the filename is not, and vice versa.
        lines.append(f"{i}. {doc['name']}"
                     + (f" — {description}" if description else ""))
    return "\n".join(lines)


def _parse_ids(reply: Any, count: int) -> set[int] | None:
    """The 1-based indices the model chose, or None if it said nothing usable."""
    if isinstance(reply, dict):
        raw = reply.get("ids")
    else:
        return None
    if not isinstance(raw, list):
        return None

    chosen: set[int] = set()
    for item in raw:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        # Out-of-range indices are dropped rather than clamped: a model that
        # invents "9" out of five documents is guessing, and clamping would
        # turn that guess into a real selection.
        if 1 <= n <= count:
            chosen.add(n)
    return chosen or None


def choose(session, question: str, allowed: dict[str, str],
           chat=None) -> set[str] | None:
    """
    The subset of `allowed` this question could be answered from.

    `allowed` is document_id -> name, exactly as `_allowed_documents` returns.
    Returns a subset of its keys, or None meaning "keep all of them".
    """
    if len(allowed) < MIN_DOCUMENTS:
        return None

    from database.entities.document import Document

    rows = (
        session.query(Document.id, Document.name, Document.description)
        .filter(Document.id.in_([_uuid(i) for i in allowed]))
        .all()
    )
    documents = [
        {"id": str(doc_id), "name": name, "description": description}
        for doc_id, name, description in rows
    ]
    # Routing on names alone is guesswork; this feature is the descriptions.
    if not any((d["description"] or "").strip() for d in documents):
        log.debug("No document descriptions; skipping the router")
        return None

    documents.sort(key=lambda d: d["name"] or "")
    key = (question.strip().lower(),
           tuple(sorted((d["id"], d["description"] or "") for d in documents)))
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]

    result: set[str] | None = None
    try:
        if chat is None:
            from funcs.rag.load_models import json_chat as chat
        prompts = _router_prompts()
        if prompts is None:
            return None
        router_system, router_user = prompts
        reply = chat(router_system,
                     router_user.format(question=question,
                                        catalogue=_catalogue(documents)))

        indices = _parse_ids(reply, len(documents))
        log.debug("Router reply for %r: %s -> %s", question[:60], reply, indices)
        if indices and len(indices) < len(documents):
            result = {documents[i - 1]["id"] for i in sorted(indices)}
            log.info("Router kept %d/%d documents: %s",
                     len(result), len(documents),
                     ", ".join(documents[i - 1]["name"] for i in sorted(indices)))
        # indices covering everything is the same as no opinion, and saying so
        # keeps the caller's code path identical.
    except json.JSONDecodeError:
        # The model answered with something that is not an object. Recoverable,
        # and not worth a traceback on every query: json_chat has already
        # logged what came back, and the outcome -- keep every document -- is
        # exactly the same as having no opinion.
        log.info("Router reply was not JSON; keeping every document")
        result = None
    except Exception:
        # Fails open. See the module docstring: a wrong exclusion is silent and
        # total, a wrong inclusion is a rounding error.
        log.exception("Document router failed; keeping every document")
        result = None

    with _lock:
        _cache[key] = (now, result)
        if len(_cache) > 512:
            for stale in [k for k, (t, _) in _cache.items()
                          if now - t > CACHE_SECONDS]:
                _cache.pop(stale, None)
    return result


def _uuid(value: str):
    """Parse a string as a UUID; return the input unchanged if it is not one."""
    from uuid import UUID
    try:
        return UUID(value)
    except (TypeError, ValueError):
        return value


def invalidate() -> None:
    """
    Drop the caches. Call after a document is added, edited or removed.

    Also clears the cached router prompts, so editing one in the dashboard
    takes effect without restarting the process.
    """
    global _prompts
    with _lock:
        _cache.clear()
        _prompts = None