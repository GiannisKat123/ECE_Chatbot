"""
Application entry point.

Creates the FastAPI app and wires together:

* the lifespan hook that warms up the models (embedding model, cross-encoder,
  corpus index) before requests are served, and starts the daily
  website/staff refresh (``funcs.source_refresh``);
* CORS, using the origins from ``settings.CORS_ORIGIN``;
* a global handler that turns any ``SQLAlchemyError`` into a 503;
* the ``/health`` (liveness) and ``/health/ready`` (readiness) probes;
* every API router from ``api/fast_api.py``.

Run with::

    uvicorn main:app --host 0.0.0.0 --port 8000
"""
import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from api.fast_api import router
from database.config.config import settings
from funcs import funcs, source_refresh, warmup

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Startup / shutdown hook for the app.

    Startup loads the models through ``warmup.start``. Shutdown has nothing to
    release: the models live in process memory and go away with the process.

    ``WARMUP_BLOCKING`` decides whether the port waits for the models
    (true) or warm-up runs in a background thread while ``/health/ready``
    reports 503 (false, the default). Expired login sessions are pruned once
    at startup, and the daily source-refresh scheduler is started (and
    stopped on shutdown).
    """
    # Load the embedding model, the cross-encoder and the corpus index before
    # the first request rather than during it. Set WARMUP_BLOCKING=true to
    # hold the port until they are ready; the default warms in a background
    # thread so `--reload` stays usable.
    # FIX: this passed blocking=True unconditionally, so settings.WARMUP_BLOCKING
    # was dead config and the `--reload` case warmup.start() documents could not
    # be reached. It also meant the port stayed unbound until the ~2GB
    # cross-encoder finished loading, so /health/ready could never observe
    # "still loading" -- by the time anything could call it, warmup was over.
    # FIXED (now actually): honour the setting instead of blocking=True.
    warmup.start(blocking=settings.WARMUP_BLOCKING)
    # Housekeeping: SessionDao.deleteExpired existed but nothing called it, so
    # the session table grew forever. Once per start is enough; a failure here
    # must not stop the app from serving.
    try:
        removed = funcs.purge_expired_sessions()
        log.info("Removed %d expired login sessions", removed)
    except Exception:
        log.exception("Could not prune expired login sessions")
    # Daily website/staff refresh (SOURCE_REFRESH_* settings). It runs in this
    # process because this process owns the in-memory vector index; see
    # funcs/source_refresh.py. A scheduler that fails to start must not stop
    # the API from serving.
    try:
        source_refresh.start_scheduler()
    except Exception:
        log.exception("Could not start the daily source refresh")
    yield
    # The models are process-local and die with it; only the scheduler thread
    # is told to stop.
    source_refresh.stop_scheduler()


app = FastAPI(title='RAG Admin Dashboard API', version='1.0.0', lifespan=lifespan)

# FIX: was `settings.CORS_ORIGINS`, which does not exist -- config.py declares
# CORS_ORIGIN (singular) and exposes the parsed list as the `cors_origins`
# property. This line runs at import time, so it raised AttributeError before
# uvicorn ever bound a port: the app did not start at all.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)


@app.exception_handler(SQLAlchemyError)
def db_error_handler(request: Request, exc: SQLAlchemyError):
    """
    Turn any unhandled database error into ``503 {"detail": ...}``.

    The full error is logged; the client gets a generic message so table
    names or SQL never leak into a response.
    """
    log.error("Database error on %s", request.url.path, exc_info=exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={'detail': "A database error occurred"},
    )


@app.get('/health', tags=['ops'])
def health():
    """Liveness: is the process up. Always cheap, never touches a model."""
    return {'status': 'ok'}


@app.get('/health/ready', tags=['ops'])
def ready(response: Response):
    """
    Readiness: are the models loaded.

    Returns 503 until warmup completes, so a load balancer keeps the instance
    out of rotation rather than routing the first user into a cold start. The
    per-stage breakdown means a failure names itself instead of surfacing as a
    slow query later.
    """
    state = warmup.status()
    if not state['ready']:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return state


app.include_router(router)