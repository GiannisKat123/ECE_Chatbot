"""
HTTP API routes.

Routers and who may call them:

=================  ==============  =============================================
Prefix             Guard           Purpose
=================  ==============  =============================================
``/auth``          none / staff    login, logout, current user
``/documents``     staff           upload, list, edit, reindex, delete documents
``/prompts``       staff           read and save prompt templates
``/config``        staff           chunking + retrieval settings, extractors,
                                  daily source refresh (status / run now)
``/playground``    staff           test questions against the live pipeline
``/admins``        admin           manage admin/editor accounts
``/chat``          public          website widget; rate-limited and capped
=================  ==============  =============================================

"staff" means an admin or an editor. Guards are set on the router itself, so a
route added to a router automatically gets its protection.

Streaming endpoints answer with Server-Sent Events built by ``sse()``; the
event sequence is ``[status] -> sources -> token* -> done | error``.

Business logic lives in ``funcs`` (not in this file); routes only validate,
translate errors into HTTP status codes, and schedule background work.
"""
import logging

from fastapi import (
    APIRouter,
    Response,
    HTTPException,
    Cookie,
    UploadFile,
    File,
    Depends,
    status,
    Query,
    BackgroundTasks,
    Form,
    Request
)
from fastapi.responses import StreamingResponse
import json
from api import models
from funcs import funcs, indexing, source_refresh
from funcs.utils import create_access_token, require_admin, require_staff, COOKIE_NAME
from database.config.config import settings
from database.entities.document import Document, DocumentStatus
from funcs.storage import UploadRejected, delete_file, save_upload, verify_extractable
from funcs.funcs import REQUIRED_PLACEHOLDERS
from funcs import rules as rules_mod
from uuid import UUID
from threading import BoundedSemaphore, Lock
import time
from collections import defaultdict, deque

log = logging.getLogger(__name__)

# Top-level router that main.py mounts; every sub-router is included into it
# at the bottom of this file.
router = APIRouter()
auth_rooter = APIRouter(prefix='/auth', tags=['auth'])
doc_router = APIRouter(prefix='/documents', tags=['documents'], dependencies=[Depends(require_staff)])
prompt_router = APIRouter(prefix='/prompts', tags=['prompts'], dependencies=[Depends(require_staff)])
config_router = APIRouter(prefix='/config', tags=['config'], dependencies=[Depends(require_staff)])
play_router = APIRouter(prefix='/playground', tags=['playground'], dependencies=[Depends(require_staff)])
# Account management is the one area an editor may not reach, so this router
# keeps `require_admin` while the others moved to `require_staff`. The
# dependency sits on the
# ROUTER, matching the other admin areas, so a route added here later cannot be
# left unprotected by omission.
admin_router = APIRouter(prefix='/admins', tags=['admins'], dependencies=[Depends(require_admin)])
public_router = APIRouter(prefix = '/chat', tags=['public-chat'])

@auth_rooter.post('/login', response_model=models.UserDetails)
def login(data: models.UserCredentials, response: Response):
    """
    Sign in with username and password.

    On success: creates a JWT (claims ``sub``, ``role``, ``email``), stores it
    as a server-side session row, and sets it as an HttpOnly cookie.

    Returns the user's details. Errors: 401 (or the code ``funcs.login_user``
    returns) on bad credentials.
    """
    auth_res = funcs.login_user(username=data.username, password=data.password)
    # FIX: HTTPException takes `status_code`, not `error_code` -- so a failed
    # login raised TypeError (500) instead of returning 401.
    if isinstance(auth_res, models.ErrorMessage):
        raise HTTPException(status_code=auth_res.error_code, detail=auth_res.error_message)

    access_token, expires = create_access_token(
        {'sub': auth_res.username, 'role': auth_res.role, 'email': auth_res.email}
    )
    # FIX: funcs.create_token is (session, username, token, expires_at) and
    # `token` was not being passed -- so EVERY SUCCESSFUL login raised
    # TypeError. The session row was never written either, which means
    # session_is_active() would have rejected the cookie even if it had.
    funcs.create_token(username=auth_res.username, token=access_token, expires_at=expires)

    response.set_cookie(
        key=COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite=settings.COOKIE_SAMESITE,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path='/'
    )
    return auth_res


@auth_rooter.post('/logout', status_code=status.HTTP_204_NO_CONTENT)
def logout(token: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    """
    Sign out: revoke the session server-side and delete the cookie.

    Always 204, also when there is no cookie, so the client can call it
    unconditionally.
    """
    # FIX: called as revoke_token(token=...) against a signature of
    # (session, token_id) -> TypeError. funcs.revoke_token now names the
    # parameter `token` to match what it actually receives (a JWT string).
    if token:
        funcs.revoke_token(token=token)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(key=COOKIE_NAME, path='/')
    return response


@auth_rooter.get('/me', response_model=models.UserDetails)
def me(user: models.UserDetails = Depends(require_staff)):
    """
    Who is signed in. `require_staff`, not `require_admin`.

    auth_context calls this on every mount and treats any failure as "signed
    out". With `require_admin` an editor logged in successfully, got a cookie,
    and was then bounced straight back to the login page by ProtectedRoute --
    which looks precisely like a cookie that was never set, and sends you
    looking at set_cookie instead of here.

    It was missed when the other routers moved to require_staff because
    auth_rooter has no router-level dependency; this is the only route on it
    that guards anything.
    """
    return user


# FIX: the frontend requests '/documents/' with a trailing slash while it POSTs
# to '/documents' without one, which produced a 307 on every list call.
# Registering both paths on the same handler removes the redirect without
# needing the client to change. (endpoints.ts is also fixed, but a redirecting
# upload is nasty enough to be worth belt and braces.)
@doc_router.get('', response_model=list[models.Doc])
@doc_router.get('/', response_model=list[models.Doc], include_in_schema=False)
def list_documents(index_name: str | None = Query(default=None)):
    """List documents, optionally only those of one logical ``index_name``."""
    return funcs.get_doc_index(index_name=index_name)


def _ingest(document_id: UUID) -> None:
    """
    Background task: chunk, embed and index one document.

    Moves the document to 'processing', builds its chunks, and on any error
    marks it 'failed' with the error text, so the UI shows a failure instead of
    an endless spinner. Never raises: it runs after the response was sent.
    """
    try:
        # FIX: was models.DocStatus.PROCESSING.value. models.DocStatus is a
        # typing Literal, not an Enum, so that was an AttributeError on the
        # first line -- and because this runs in a BackgroundTask, the upload
        # still returned 201 while the document sat at 'pending' forever with
        # no error recorded. That is the indefinite spinner in the UI.
        funcs.set_doc_status(document_id=document_id, status=DocumentStatus.PROCESSING.value)
        n = funcs.create_doc_chunks(document_id=document_id)
        # FIX: print() does not do %-formatting; this printed the literal
        # format string followed by a tuple.
        log.info("Indexed document %s (%d chunks)", document_id, n)
    except Exception as exc:
        log.exception("Indexing failed for %s", document_id)
        funcs.set_doc_status(
            document_id=document_id,
            status=DocumentStatus.FAILED.value,
            error_message=str(exc)
        )


@doc_router.post('', response_model=models.Doc, status_code=status.HTTP_201_CREATED)
def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    index_name: str | None = Form(default='default'),
    link: str | None = Form(default=None),
    description: str | None = Form(default=None),
    selected: bool = Form(default=True)
):
    """
    Upload a document (multipart form) and queue it for indexing.

    Steps: save the file, check text can be extracted from it, insert the
    document row as 'pending', then index it in a background task. Poll
    ``GET /documents/{id}`` to see it become 'ready' or 'failed'.

    Returns 201 with the new document; 422 if the file is rejected (too
    large, unsupported type, nothing extractable).
    """
    # Trimmed to None rather than kept as '': an empty string and "no
    # description" are the same thing to every reader, and storing both means
    # every consumer has to check for two falsy values instead of one.
    description = (description or "").strip() or None

    document = Document(
        name=name or file.filename,
        type=(file.filename or "").rsplit(".", 1)[-1].lower(),
        index_name=index_name or 'default',
        link=link,
        description=description,
        selected=selected
    )

    saved = None
    try:
        saved = save_upload(file.file, file.filename or 'upload', document.id)
        verify_extractable(saved['storage_path'])
    except UploadRejected as exc:
        # FIX: a rejected file was left on disk (save_upload had already written it).
        if saved:
            delete_file(saved['storage_path'])
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    finally:
        file.file.close()

    document.storage_path = saved['storage_path']
    document.checksum = saved['checksum']
    document.size_bytes = saved['size_bytes']
    document.type = saved['type']
    try:
        created = funcs.create_doc(document=document)
    except Exception:
        # FIX: a failed insert left an orphaned upload on disk.
        delete_file(document.storage_path)
        raise
    background.add_task(_ingest, created.id)
    return created


@doc_router.get('/{document_id}', response_model=models.Doc)
def get_document(document_id: UUID):
    """One document by id; 404 if it does not exist."""
    doc = funcs.get_doc(document_id=document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


# FIX: this and the next handler were both also called `get_document`. The
# routes still registered (the decorator runs before the rebinding), but
# FastAPI derives operationId from the function name, so a generated client
# would have three colliding operations -- and the module-level name only ever
# referred to the last one.
@doc_router.patch('/{document_id}', response_model=models.Doc)
def update_document(document_id: UUID, payload: models.DocUpdate):
    """
    Edit a document's details (name, index, link, description, selected).

    Only fields present in the body change. Does not reindex. 404 if missing.
    """
    fields = payload.model_dump(exclude_unset=True)
    # Same rule as the upload route: an empty description is no description.
    if "description" in fields:
        fields["description"] = (fields["description"] or "").strip() or None
    doc = funcs.update_doc(document_id=document_id, **fields)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@doc_router.patch('/{document_id}/selected', response_model=models.Doc)
def set_document_selected(document_id: UUID, payload: models.DocSelect):
    """Include (true) or exclude (false) a document from retrieval; 404 if missing."""
    # FIX: payload.select -> payload.selected, matching both the corrected
    # DocSelect model and what the frontend actually sends.
    doc = funcs.set_doc_selected(document_id=document_id, selected=payload.selected)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@doc_router.post('/{document_id}/reindex', response_model=models.Doc, status_code=status.HTTP_202_ACCEPTED)
def reindex_document(document_id: UUID, background: BackgroundTasks):
    """
    Throw away a document's chunks and index it again from the stored file.

    The document goes back to 'pending' with zero chunks and the work runs in
    the background. Returns 202; 404 if the document does not exist.
    """
    doc = funcs.get_doc(document_id=document_id)
    if doc is None: raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    funcs.del_doc_chunks(document_id=document_id)
    updated = funcs.set_doc_status(
        document_id=document_id,
        status = DocumentStatus.PENDING.value,
        error_message='',
        n_chunks = 0
    )    
    background.add_task(_ingest, document_id)
    return updated or doc

@doc_router.get('/{document_id}/chunks', response_model=list[models.Chunk])
def list_chunks(document_id: UUID):
    """The chunks of a document, in document order."""
    return funcs.get_doc_chunks(document_id=document_id)


@doc_router.delete('/{document_id}', status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: UUID):
    """Delete a document and its chunks. 204 on success, 404 if missing."""
    if not funcs.delete_doc(document_id=document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@prompt_router.get('', response_model=list[models.Prompt])
def list_prompts():
    """All prompt templates."""
    return funcs.get_prompts()


@prompt_router.get('/{prompt_type}', response_model=models.Prompt)
def get_prompt(prompt_type: str):
    """The template of one prompt type; 404 if it was never saved."""
    prompt = funcs.get_prompt(prompt_type=prompt_type)
    if prompt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Prompt not found")
    return prompt


@prompt_router.put('', response_model=models.Prompt)
def upsert_prompt(payload: models.PromptUpsert):
    """
    Create or replace the template of a prompt type.

    422 if the type is unknown or the text lacks a placeholder that type
    requires (see ``REQUIRED_PLACEHOLDERS``).
    """
    # A template missing {retrieved_context} silently produces an ungrounded
    # assistant -- fluent, confident, and answering from the model's own
    # knowledge. Reject it here rather than discover it in production.
    if payload.type not in REQUIRED_PLACEHOLDERS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown prompt type: {payload.type!r}"
        )
    missing = sorted(
        p for p in REQUIRED_PLACEHOLDERS.get(payload.type, set())
        if p not in payload.context
    )
    if missing:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"The prompt must contain {', '.join(missing)}"
        )
    return funcs.upsert_prompt(prompt_type=payload.type, context=payload.context)


@config_router.get("/retrieval", response_model=models.RetrievalConfig)
def read_retrieval_config():
    """The current retrieval rules and their preset name."""
    return funcs.get_retrieval_config()


@config_router.get("/retrieval/presets", response_model=dict[str, dict])
def read_retrieval_presets():
    """Starting points: `generic` (no domain rules) and shipped corpora."""
    return rules_mod.PRESETS


@config_router.put("/retrieval", response_model=models.RetrievalConfig)
def write_retrieval_config(payload: models.RetrievalConfigUpdate):
    """Save new retrieval rules. 422 with the parser's message if they are invalid."""
    try:
        rules_mod.parse(payload.rules)
    except rules_mod.RuleError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return funcs.update_retrieval_config(rules=payload.rules, preset=payload.preset)


@config_router.get("/extractors", response_model=dict[str, object])
def read_extractors():
    """
    Which document conversion tools this machine actually has.

    FIX: this imported `doc_parsing.extractors`, a module that does not exist
    in the project, so every call failed with ImportError (500). It now
    reports the configured backend and checks the real dependencies directly:
    docling (tier-2 conversion and routing), pdfplumber (table geometry, the
    study guide) and the `pdftotext` binary from poppler (study guide layout).
    """
    import importlib.util
    import shutil

    available = {
        "docling": importlib.util.find_spec("docling") is not None,
        "pdfplumber": importlib.util.find_spec("pdfplumber") is not None,
        "pdftotext": shutil.which("pdftotext") is not None,
    }
    return {
        "configured": settings.DOC_BACKEND,
        "available": available,
        # The tier-1 parsers ignore DOC_BACKEND by design; saying so here
        # saves someone changing it and wondering why the study guide is
        # unchanged.
        "applies_to": "generic (tier-2) documents only",
    }


@config_router.get("", response_model=models.Config)
def read_config():
    """The chunking configuration (created with defaults on first read)."""
    return funcs.get_chunking_config()


@config_router.put("", response_model=models.Config)
def write_config(
    payload: models.ConfigUpdate,
    background: BackgroundTasks,
    reindex: bool = Query(True, description="Re-chunk every document with the new settings"),
):
    """
    Save the chunking configuration.

    With ``?reindex=true`` (the default) every document is re-ingested in the
    background, so the whole index uses the same chunk settings. 422 if the
    values are inconsistent (see ``ConfigUpdate.validated``).
    """
    try:
        payload.validated()
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    # FIX: funcs.update_chunking_config was (session, config: ChunkingConfig)
    # and this called it with **payload.model_dump() -> TypeError on every
    # save. funcs now takes the individual fields, which is what this call
    # site always assumed.
    config = funcs.update_chunking_config(**payload.model_dump())
    if reindex:
        # Existing chunks were produced under the old settings; leaving them
        # in the index means retrieval mixes two chunk sizes.
        for document_id in funcs.all_document_ids():
            background.add_task(_ingest, document_id)
    return config


@config_router.get('/source-refresh')
def read_source_refresh():
    """
    State of the daily website/staff refresh: whether it is enabled, its time
    and time zone, the next scheduled run, whether a run is in progress, and
    the report of the last run (per source: created / updated / unchanged /
    failed, with added/updated/removed/kept record counts).
    """
    return source_refresh.status()


@config_router.post('/source-refresh', status_code=status.HTTP_202_ACCEPTED)
def run_source_refresh():
    """
    Start a refresh now, in the background, instead of waiting for the
    scheduled time. 202 with the current state; 409 if a run is in progress.
    Poll ``GET /config/source-refresh`` for the result.
    """
    if not source_refresh.trigger_now():
        raise HTTPException(status.HTTP_409_CONFLICT, "A source refresh is already running")
    return source_refresh.status()


@play_router.get("/sources", response_model=dict[str, int])
def list_sources():
    """Chunk count per source name, for the playground scope panel."""
    return funcs.retrieval_sources()


@admin_router.get('', response_model=list[models.UserDetails])
@admin_router.get('/', response_model=list[models.UserDetails], include_in_schema=False)
def list_admin_accounts():
    """Existing accounts, so the screen can show who already has access."""
    return funcs.list_admins()


@admin_router.post('', response_model=models.UserDetails,
                   status_code=status.HTTP_201_CREATED)
@admin_router.post('/', response_model=models.UserDetails,
                   status_code=status.HTTP_201_CREATED, include_in_schema=False)
def create_admin_account(payload: models.AdminCreate,
                         actor: models.UserDetails = Depends(require_admin)):
    """
    Create a new administrator.

    `actor` comes from the cookie rather than the body: who performed this is
    not something the caller gets to assert. It is logged, because creating an
    account with full access is worth an audit line.

    Both paths are registered for the same reason as /documents: the frontend
    posts without a trailing slash and lists with one, and a 307 on a POST
    drops the body on some clients.
    """
    result = funcs.create_admin(
        username=payload.username,
        email=payload.email,
        password=payload.password,
        role=payload.role,
    )
    if isinstance(result, models.ErrorMessage):
        raise HTTPException(status_code=result.error_code,
                            detail=result.error_message)
    log.info("Admin %r created account %r", actor.username, result.username)
    return result


@admin_router.delete('/{username}', status_code=status.HTTP_204_NO_CONTENT)
def delete_admin_account(username: str,
                         actor: models.UserDetails = Depends(require_admin)):
    """
    Delete an administrator or editor.

    `actor` comes from the cookie, so "who is deleting" cannot be spoofed by
    the caller, and it is what the self-deletion guard compares against.
    """
    result = funcs.delete_user(username=username, actor=actor.username)
    if result is not None:
        raise HTTPException(status_code=result.error_code,
                            detail=result.error_message)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@play_router.post("/query", response_model=models.PlaygroundResponse)
def playground_query(payload: models.PlaygroundRequest):
    """
    Answer a question with the live pipeline and return answer + sources.

    For staff testing. 502 with the error text if anything in retrieval or
    generation fails.
    """
    try:
        # FIX: called with question=/top_n= against a signature of
        # (session, query, top_k, ...) that was also missing @transactional.
        # The whole chain now uses question/top_n end to end.
        # FIX: was print("Payload", payload.history), which wrote every
        # playground conversation to stdout.
        log.debug("Playground query with %d history turns", len(payload.history))
        result = funcs.run_playground(
            question=payload.question,
            history=[m.model_dump() for m in payload.history],
            where=payload.where,
            top_n=payload.top_n,
        )
            
    except Exception as exc:
        log.exception("Playground query failed")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Query failed: {exc}") from exc
    return result

    
def sse(event:str, data: dict) -> str:
    """
    Format one Server-Sent Event frame.

    Example: ``sse("token", {"text": "Hi"})`` ->
    ``'event: token\\ndata: {"text": "Hi"}\\n\\n'``.
    """
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"

@play_router.post('/query/stream')
def playground_query_stream(payload: models.PlaygroundRequest):
    """
    Streamed version of ``/playground/query`` (``text/event-stream``).

    Retrieval runs BEFORE the stream opens, so a retrieval failure is a
    normal 502. After that, events are: ``sources`` (passages and the
    normalised question), ``token`` (one per generated piece), then ``done``,
    or ``error`` if generation fails mid-way.
    """
    try:
        prepared = funcs.prepare_playground(
            question = payload.question,
            history = [m.model_dump() for m in payload.history],
            where = payload.where,
            top_n = payload.top_n
        )
    except Exception as exc:
        log.exception("Playground preparation failed")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Query failed: {exc}") from exc
    
    def frames():
        """Yield the SSE stream: the sources first, then answer tokens, then the end event."""
        yield sse("sources", {
            'sources': prepared['sources'],
            'normalized_question': prepared['normalized_question']
        })
        try:
            for delta in indexing.stream_answer(prepared):
                yield sse('token', {'text': delta})
        except Exception as exc:
            log.exception("Playground generation failed mid-stream")
            yield sse('error', {'detail': str(exc)})
            return 
        yield sse('done',{})
        
    return StreamingResponse(
        frames(), media_type='text/event-stream',
        headers = {
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        }
    )


# --- Public chat protection -------------------------------------------------
# _slots caps how many public answers are generated at once; _hits keeps, per
# client IP, the timestamps of recent requests for the sliding-window rate
# limit. Both live in this process's memory: with several workers, each worker
# enforces its own limits.
_slots = BoundedSemaphore(settings.PUBLIC_MAX_CONCURRENT)
_hits: dict[str, deque[float]] = defaultdict(deque)
_hits_lock = Lock()

def _acquire_slot() -> None:
    """
    Take one generation slot without waiting.

    Raises 503 with ``Retry-After: 15`` when all slots are busy. The caller
    must release the slot (``_slots.release()``) when it is done.
    """
    if not _slots.acquire(blocking=False):
        log.warning("Public chat at capacity (%d in flight)", settings.PUBLIC_MAX_CONCURRENT)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Ο βοηθός εξυπηρετεί αυτή τη στιγμή πολλούς φοιτητές. "
            "Δοκίμασε ξανά σε λίγο.",
            headers={"Retry-After": "15"},
        )
 
 
def _client_ip(request: Request) -> str:
    """The caller's IP: first X-Forwarded-For entry if present, else the socket peer."""
    # X-Forwarded-For is only trustworthy behind a proxy that sets it. If the
    # app is ever exposed directly, a caller can forge this header and defeat
    # the limit -- so terminate TLS behind nginx/Apache and let it rewrite the
    # header.
    forwarded = request.headers.get('x-forwarded-for')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.client.host if request.client else 'unknown'
 
 
def _rate_limit(request: Request) -> None:
    """
    Sliding-window rate limit per client IP.

    Allows ``PUBLIC_RATE_LIMIT`` requests per ``PUBLIC_RATE_WINDOW_SECONDS``.
    Raises 429 with ``Retry-After`` (seconds until the oldest request leaves
    the window) when exceeded; otherwise records this request.
    """
    now = time.monotonic()
    window = settings.PUBLIC_RATE_WINDOW_SECONDS
    limit = settings.PUBLIC_RATE_LIMIT
 
    ip = _client_ip(request)
    with _hits_lock:
        bucket = _hits[ip]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= limit:
            retry = int(window - (now - bucket[0])) + 1
            log.warning("Rate limit hit for %s", ip)
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                f"Πολλά αιτήματα. Δοκίμασε ξανά σε {retry} δευτερόλεπτα.",
                headers={"Retry-After": str(retry)},
            )
        bucket.append(now)
 
        # Unbounded dict growth is a slow memory leak on a public endpoint.
        # Swept here rather than on a timer so it needs no background task.
        if len(_hits) > 10_000:
            stale = [k for k, v in _hits.items() if not v or now - v[-1] > window * 4]
            for k in stale:
                del _hits[k]
            
# Fields the public widget may receive. Everything else stays internal.
# FIX: _public_source returned each source unchanged, and the streaming route
# has no response model, so the website received every key -- including
# `source`, which holds the absolute server path of the uploaded file, and the
# internal document id. `text` stays: the widget shows the passage when a
# footnote is opened.
_PUBLIC_SOURCE_FIELDS = (
    "node_id", "title", "kind", "document_name", "section", "pages", "url",
    "course_code", "text",
)


def _public_source(source: dict) -> dict:
    """
    Shape a source before it is sent to the public widget.

    Keeps only ``_PUBLIC_SOURCE_FIELDS``. ``source`` (a server file path) is
    reduced to the bare file name, which the widget uses as a title fallback.
    """
    shaped = {key: source.get(key) for key in _PUBLIC_SOURCE_FIELDS}
    raw = source.get("source")
    shaped["source"] = str(raw).replace("\\", "/").rsplit("/", 1)[-1] if raw else None
    return shaped
    
@public_router.post('/query/stream')
def public_chat_stream(payload: models.PublicQuery, request: Request):
    """
    Streamed answer for the website widget (``text/event-stream``).

    Rate limit and slot are checked first (429 / 503 as normal HTTP errors).
    Then the events are: ``status`` (sent immediately, before retrieval),
    ``sources``, ``token`` per generated piece, and ``done`` -- or ``error``
    with a Greek message if retrieval or generation fails. The slot is held
    until the stream ends or the visitor disconnects.
    """
    _rate_limit(request)
    # Held until the stream finishes, not just until retrieval returns:
    # generation is the part that occupies the model, and releasing early would
    # let the cap count only retrieval.
    _acquire_slot()
 
    def frames():
        """Yield the SSE stream for a public chat request and release the slot when it ends."""
        try:
            # Sent BEFORE retrieval, not after.
            #
            # Retrieval plus reranking can take half a minute, and until the
            # first byte lands the client cannot distinguish "working" from
            # "a proxy is buffering this stream". Ours concluded the latter,
            # aborted, and retried against the non-streaming endpoint -- so
            # every slow question ran the entire pipeline twice, concurrently,
            # at double the cost.
            #
            # One frame up front removes the ambiguity: the connection is
            # provably alive, so the client switches to its (much longer) idle
            # timeout and waits.
            yield sse("status", {"state": "searching"})
 
            try:
                prepared = funcs.prepare_playground(
                    question=payload.question,
                    history=[m.model_dump() for m in payload.history],
                    where=None,
                    top_n=settings.PUBLIC_TOP_K,
                )
            except Exception:
                # Cannot be an HTTPException any more: the status line went out
                # with the first frame, so failure has to travel as an event.
                log.exception("Public chat preparation failed")
                yield sse("error", {
                    "detail": "Η υπηρεσία δεν είναι διαθέσιμη αυτή τη στιγμή.",
                })
                return
 
            yield sse("sources", {
                "sources": [_public_source(s) for s in prepared["sources"]],
            })
 
            try:
                for delta in indexing.stream_answer(prepared):
                    yield sse("token", {"text": delta})
            except Exception:
                log.exception("Public chat generation failed mid-stream")
                yield sse("error", {"detail": "Η απάντηση διακόπηκε. Δοκίμασε ξανά."})
                return
 
            yield sse("done", {})
        finally:
            # finally, not a trailing release: if the visitor closes the tab
            # mid-answer the generator is closed rather than exhausted, and a
            # release placed after the last yield never runs. Leak one slot per
            # abandoned request and the service stops accepting anyone.
            _slots.release()
 
    return StreamingResponse(
        frames(),
        media_type='text/event-stream',
        headers={
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
 
 
@public_router.post('/query', response_model=models.PublicAnswer)
def public_chat(payload: models.PublicQuery, request: Request):
    """
    Non-streaming fallback.
 
    Kept because some corporate proxies buffer text/event-stream into a single
    delivery, which makes the streaming endpoint look broken rather than slow.
    The widget falls back to this when no token arrives.
    """
    _rate_limit(request)
    _acquire_slot()
 
    try:
        result = funcs.run_playground(
            question=payload.question,
            history=[m.model_dump() for m in payload.history],
            where=None,
            top_n=settings.PUBLIC_TOP_K,
        )
    except Exception as exc:
        log.exception("Public chat failed")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Η υπηρεσία δεν είναι διαθέσιμη αυτή τη στιγμή.",
        ) from exc
    finally:
        _slots.release()
 
    result["sources"] = [_public_source(s) for s in result["sources"]]
    return result
 
# Mount every sub-router on the top-level router that main.py includes.
for sub in (auth_rooter, doc_router, prompt_router, config_router, play_router,
            admin_router, public_router):
    router.include_router(sub)