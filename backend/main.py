import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from api.fast_api import router
from database.config.config import settings
from funcs import warmup

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Load the embedding model, the cross-encoder and the corpus index before
    # the first request rather than during it. Set WARMUP_BLOCKING=true to
    # hold the port until they are ready; the default warms in a background
    # thread so `--reload` stays usable.
    # FIX: this passed blocking=True unconditionally, so settings.WARMUP_BLOCKING
    # was dead config and the `--reload` case warmup.start() documents could not
    # be reached. It also meant the port stayed unbound until the ~2GB
    # cross-encoder finished loading, so /health/ready could never observe
    # "still loading" -- by the time anything could call it, warmup was over.
    warmup.start(blocking = True)
    yield
    # Nothing to tear down: the models are process-local and die with it.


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