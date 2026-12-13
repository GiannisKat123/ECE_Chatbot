# syntax=docker/dockerfile:1
#
# deploy/Dockerfile -- one multi-stage file for the whole deployment. Built
# with the repository root as context (see docker-compose.yml).
#
# Four stages:
#
#   admin-build   builds the dashboard SPA        (intermediate)
#   chat-build    builds the chat widget bundle   (intermediate)
#   backend       the FastAPI app                 -> service `web`
#   proxy         nginx + the built SPA + widget  -> service `nginx`
#
# Compose builds `backend` and `proxy` by target; the two *-build stages are
# only used through `COPY --from` in `proxy`, so nothing from Node ends up in
# the final images.
#
# The SPA is served by nginx, not by FastAPI. Two reasons: nginx serves static
# files far better than a Python worker, and it puts the dashboard and the API
# on the SAME ORIGIN -- so the admin cookie is first-party and CORS does not
# apply to it at all. Only the WordPress widget is cross-origin, and it is the
# only thing CORS_ORIGIN needs to list.

# ---------------------------------------------------------------- admin SPA
FROM node:20-alpine AS admin-build

WORKDIR /app

# Copied first and installed on their own so an edit to source does not
# invalidate the dependency layer -- npm install is the slow step. This only
# holds if .dockerignore excludes node_modules; otherwise the COPY below
# overwrites what npm ci just installed, with binaries built for the host
# platform rather than alpine.
#
# The `*` after package-lock.json makes the lockfile optional, and
# `npm ci || npm install` falls back to a non-reproducible install when it is
# missing or out of sync. Commit the lockfile to get exact versions.
COPY admin_frontend/package.json admin_frontend/package-lock.json* ./
RUN npm ci || npm install
RUN npm audit fix || true

COPY admin_frontend/ ./

# The dashboard calls `/api` by default (see client.ts), which nginx proxies to
# the backend on the same origin. Overridable at build time for a split
# deployment.
#
# .dockerignore excludes admin_frontend/.env so this ARG is the only source of
# the value -- a stray .env in the build context would otherwise take
# precedence over it and silently produce a build pointing somewhere else.
ARG VITE_API_BASE=/api
ENV VITE_API_BASE=${VITE_API_BASE}

# Output: /app/dist (index.html + fingerprinted files under assets/).
RUN npm run build

# -------------------------------------------------------------- chat widget
FROM node:20-alpine AS chat-build

WORKDIR /app

# Same dependency-layer caching as admin-build above (and the same
# .dockerignore requirement for chat_frontend/node_modules).
COPY chat_frontend/package.json chat_frontend/package-lock.json* ./
RUN npm ci || npm install
RUN npm audit fix || true

COPY chat_frontend/ ./

# No build-time API setting here, unlike the dashboard. The widget reads its
# API base at RUNTIME from `window.ECE_CHAT_API`, which the host page (the
# department's WordPress site) sets before loading the bundle -- see api.ts and
# the "Embedding the widget" docs page. The same bundle therefore works for
# any deployment.
#
# vite.config.ts names the output dist/ece-chat-widget.js (hyphens). Older
# hand-built bundles were called ece_chat_widget.js (underscores); the host
# page's <script src> must use whichever name is actually deployed.
RUN npm run build

# ------------------------------------------------------------------ backend
FROM python:3.11-slim AS backend

# libgomp1 is needed by torch/sentence-transformers at runtime and is not in
# the slim image; without it the reranker import fails with a bare
# "libgomp.so.1: cannot open shared object file".
#
# gcc/g++/libffi-dev are there for pip packages that compile from source;
# libgl1/libglib2.0-0 are shared libraries that OpenCV (pulled in by the
# Docling PDF stack) loads at import; curl is for the compose healthcheck.
# The compilers stay in the final image; a separate build stage would shrink
# it but is not needed for correctness.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc g++ libffi-dev libgl1 libglib2.0-0 libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# requirements first, for the same layer-caching reason as the npm stages:
# the pip install (torch included) is by far the slowest step of the build.
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./

# Where HuggingFace caches the embedding and reranker weights. Mounted as a
# volume in compose: the reranker alone is ~2GB, and without a persistent cache
# every container restart re-downloads it before the app can answer anything.
#
# TRANSFORMERS_CACHE is deprecated in favour of HF_HOME and is not set here;
# recent transformers versions warn about it on import.
#
# PYTHONUNBUFFERED makes log lines reach `docker logs` immediately;
# PYTHONDONTWRITEBYTECODE avoids writing .pyc files into the image.
ENV HF_HOME=/models \
    SENTENCE_TRANSFORMERS_HOME=/models \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Mount points of the three compose volumes. Created here so they exist
# (owned by root, as the app runs as root) even when run without compose.
RUN mkdir -p /models /app/storage/uploads /app/vector_indexes

# Documentation only: compose uses `expose`, so 8000 is never published.
EXPOSE 8000

# --timeout 900, not the usual 120.
#
# gunicorn kills a worker that has not returned to the arbiter within the
# timeout. With WARMUP_BLOCKING=true the first boot downloads and loads a ~2GB
# cross-encoder before the worker reports in, which is why compose allows a
# 600s start_period -- this has to exceed that, or gunicorn kills the worker
# mid-download, restarts it, and it downloads again: a loop that looks like a
# hang rather than a crash.
#
# Once the worker is running, uvicorn keeps reporting in from its event loop,
# so this timeout does not limit how long a single request may take; that
# limit is nginx's proxy_read_timeout (600s in default.conf).
#
# Baking the weights into the image at build time would be the better fix and
# would let this drop back to ~300s, since only the load (not the download)
# would remain.
#
# -w 1 explicitly rather than relying on WEB_CONCURRENCY: that variable is a
# convention several hosting platforms set on their own, and a silent second
# worker means a second ~3GB copy of the models and double the per-process
# concurrency cap. Raise this only alongside a real memory measurement.
#
# --graceful-timeout 30: on `docker stop`/restart, in-flight answers get 30s
# to finish before the worker is killed. Docker's own stop timeout is 10s by
# default, so in practice Docker's SIGKILL comes first unless
# `stop_grace_period` is raised in compose.
#
# --forwarded-allow-ips makes uvicorn trust X-Forwarded-For and
# X-Forwarded-Proto from nginx. Without it every request appears to come from
# the nginx container, and the public rate limiter puts all visitors in one
# bucket -- ten questions from anyone locks out the whole site for a minute.
# The wildcard is safe only because nothing but nginx can reach port 8000:
# the service uses `expose`, not `ports`.
#
# Access and error logs go to stdout/stderr ("-"), i.e. `docker logs`.
CMD ["gunicorn", "main:app", \
     "-k", "uvicorn.workers.UvicornWorker", \
     "-b", "0.0.0.0:8000", \
     "-w", "1", \
     "--timeout", "900", \
     "--graceful-timeout", "30", \
     "--forwarded-allow-ips", "*", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]


# -------------------------------------------------------------------- proxy
FROM nginx:1.27-alpine AS proxy

# The built dashboard ships inside the nginx image rather than through a shared
# volume: a volume would keep serving the previous build after a rebuild, which
# is a genuinely confusing failure to diagnose. The same goes for the widget.
#
# Result in /usr/share/nginx/html:
#   index.html, assets/...     the dashboard (admin-build)
#   ece-chat-widget.js         the widget bundle (chat-build), served at
#                              /ece-chat-widget.js -- default.conf has a
#                              matching exact-match location for it.
COPY --from=admin-build /app/dist /usr/share/nginx/html
COPY --from=chat-build /app/dist/ece-chat-widget.js /usr/share/nginx/html
# Replaces the image's stock default server.
COPY deploy/nginx/default.conf /etc/nginx/conf.d/default.conf
