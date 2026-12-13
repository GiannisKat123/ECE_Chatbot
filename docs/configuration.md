# Configuration

Every backend setting is a field of `Settings` in
`backend/database/config/config.py`. Values come from environment variables
first, then from a `.env` file in the working directory. Unknown variables are
ignored.

Settings marked **required** have no default: if one is missing the app fails
at import with a `ValidationError` naming it. The app also validates at
startup: paths are made absolute and created, a malformed refresh time or time
zone is rejected, and inconsistent retrieval numbers are rejected.

!!! warning "Secrets"
    `.env` holds the database password, `SECRET_KEY`, `HF_TOKEN` and possibly
    `OPENAI_KEY`. It is in `.gitignore`; keep it out of the repository and out
    of Docker build contexts.

## Database

| Setting | Default | Notes |
|---|---|---|
| `DB_DRIVER_NAME` | required | SQLAlchemy driver, e.g. `postgresql+psycopg` |
| `DB_HOST`, `DB_PORT` | required | In Docker the compose file sets `host.docker.internal:5432` |
| `DB_USERNAME`, `DB_PASSWORD` | required | |
| `DB_DATABASE_NAME` | required | |
| `DB_POOL_SIZE` | `50` | Connections kept open **per process** |
| `DB_MAX_OVERFLOW` | `100` | Extra connections under load, per process. Keep workers × (pool + overflow) under Postgres `max_connections`. |
| `VECTOR_TABLE` | `""` | Reserved, unused (the index lives on disk, see `INDEX_DIR`) |

## Authentication

| Setting | Default | Notes |
|---|---|---|
| `SECRET_KEY` | required | Signs the session token |
| `ALGORITHM` | required | JWT algorithm, e.g. `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | required | Login session lifetime |
| `ROUND_ENCRYPTION` | required | Password-hashing rounds |
| `COOKIE_SECURE` | required | `true` in production (HTTPS) |
| `COOKIE_SAMESITE` | required | `lax`, `strict` or `none`. `none` only for a dashboard on another origin, and then `COOKIE_SECURE=true`. |
| `VERIFICATION_TOKEN_EXPIRE_MINUTES` | `60` | |

## Storage and index

| Setting | Default | Notes |
|---|---|---|
| `UPLOAD_DIR` | required | Where uploaded files are stored (`storage/uploads` in Docker) |
| `MAX_UPLOADED_BYTES` | required | Upload size limit. nginx separately caps bodies at 64 MB. |
| `INDEX_DIR` | `./vector_indexes` | The persisted vector index |
| `DOC_BACKEND` | `docling` | PDF conversion backend |
| `DOC_CACHE_DIR` | `./doc_conversions` | Cache of converted documents, keyed by file hash |
| `CHUNK_SIZE`, `CHUNK_OVERLAP` | `900`, `150` | Fallback only; the chunking settings saved from the dashboard win |

## Models

| Setting | Default | Notes |
|---|---|---|
| `LLM_PROVIDER` | `openai` | `openai`, `ollama` or `vllm` |
| `LLM_MODEL` | required | For vLLM, must equal the server's `--served-model-name` |
| `OPENAI_KEY` | `""` | Only for `LLM_PROVIDER=openai` |
| `VLLM_BASE_URL` | `http://127.0.0.1:8010/v1` | In Docker: `http://qwen:8000/v1` (set by compose) |
| `VLLM_API_KEY` | `""` | If the server requires one |
| `VLLM_CONTEXT_WINDOW` | `65536` | Must match the server's `--max-model-len` |
| `VLLM_MAX_TOKENS` | `2048` | Per answer |
| `VLLM_TIMEOUT`, `VLLM_MAX_RETRIES` | `300`, `2` | |
| `VLLM_THINKING` | `false` | Reasoning blocks in the chat template |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | |
| `OLLAMA_TIMEOUT` | `300` | |
| `OLLAMA_CONTEXT_WINDOW` | `16384` | Too small and Ollama silently drops the start of the prompt |
| `OLLAMA_KEEP_ALIVE` | `30m` | |
| `OLLAMA_THINKING` | `false` | |
| `EMBED_PROVIDER`, `EMBED_MODEL`, `EMBED_DIM` | required | Use a multilingual model; the corpus is Greek (e.g. `intfloat/multilingual-e5-large`) |
| `RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | A Qwen3-Reranker name switches to the instructed wrapper |
| `HF_TOKEN` | required | Downloads the embedding and reranker models |

!!! note "Changing the embedding model"
    Vectors in `INDEX_DIR` were produced by the old model. After changing
    `EMBED_MODEL` or `EMBED_DIM`, reindex every document.

## Retrieval

See [Answering a question](answering.md) for what each step does.

| Setting | Default | Notes |
|---|---|---|
| `RETRIEVAL_MODE` | `multi_query` | `vector`, `hybrid`, `multi_query` or `graph` |
| `QUERY_VARIANTS` | `2` | Paraphrases per question in `multi_query` / `graph` |
| `RERANK_ENABLED` | `true` | Cross-encoder over the candidate pool |
| `TOP_K_VECTOR`, `TOP_K_BM25` | `12`, `12` | Candidates per query from each leg |
| `POOL_SIZE` | `20` | Candidates entering the reranker |
| `PER_SOURCE_K` | `20` | Cap per source document inside the pool |
| `TOP_K` | `10` | Passages given to the LLM |
| `ROUTE_BY_DESCRIPTION` | `true` | Narrow each question to the documents whose description fits |

## Public chat

| Setting | Default | Notes |
|---|---|---|
| `DEPARTMENT_URL` | required | Linked from the refusal message |
| `PUBLIC_MAX_CONCURRENT` | required | Answers generated at once per process; extra requests get **503** |
| `PUBLIC_RATE_LIMIT` | required | Requests per client IP per window; extra requests get **429** |
| `PUBLIC_RATE_WINDOW_SECONDS` | required | Length of the sliding window |
| `PUBLIC_TOP_K` | required | Passages given to the LLM for a public answer |
| `CORS_ORIGIN` | required | Allowed origins, JSON list or comma-separated. Only cross-origin callers (the widget on another host) need to be listed. |

## Startup

| Setting | Default | Notes |
|---|---|---|
| `WARMUP_BLOCKING` | `false` | `true` holds the port closed until models are loaded (used in Docker) |

## Daily source refresh

See [Daily source refresh](source-refresh.md).

| Setting | Default | Notes |
|---|---|---|
| `SOURCE_REFRESH_ENABLED` | `true` | |
| `SOURCE_REFRESH_TIME` | `03:00` | `HH:MM`, 24-hour |
| `SOURCE_REFRESH_TIMEZONE` | `Europe/Athens` | IANA name |
| `SOURCE_REFRESH_ON_START` | `false` | Also run once after startup |
| `SOURCE_REFRESH_MIN_RATIO` | `0.5` | Reject a scrape smaller than this share of the previous one |
| `SOURCE_REFRESH_INDEX_NAME` | `default` | `index_name` of documents the refresh creates |
| `SOURCE_REFRESH_STAFF_DOCUMENT` | `staff.json` | Name(s) of the staff document, comma-separated |
| `SOURCE_REFRESH_PAGES_DOCUMENT` | `navigation_page_info.json,navigation_page_info_clean.json` | Name(s) of the website document |
| `SCRAPE_DIR` | `./scrape_data` | CA bundle and a copy of the latest merged files |

The scrapers also read two environment variables directly:
`SCRAPER_USER_AGENT` (put a real contact address in it) and
`SCRAPER_POLITE_PAUSE` (seconds between requests, default `1`).

## Frontend settings

| Setting | Where | Notes |
|---|---|---|
| `VITE_API_BASE` | `admin_frontend/.env`, build time | Leave as `/api` |
| `VITE_API_TARGET` | dev server only | Backend the dev proxy forwards to (default `http://localhost:8001`) |
| `window.ECE_CHAT_API` | host page, run time | API base for the widget, see [Chat widget](chat-widget.md) |
