# Getting started

This page sets up the three parts on one machine for development. For the
production stack see [Deployment](deployment.md).

## Prerequisites

- **Python 3.11** (the version the Docker image uses)
- **Node.js 20** for the two frontends
- **PostgreSQL**: the schema uses `JSONB` and `UUID` columns, so another
  database will not work
- **An LLM endpoint**: a vLLM or Ollama server, or an OpenAI key
- **A Hugging Face token** (`HF_TOKEN`) to download the embedding and reranker
  models. The reranker alone is about 2 GB; a GPU helps but is not required.

## 1. Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Create `backend/.env`. The required settings are listed in
[Configuration](configuration.md); the app refuses to start if any is missing.
Settings are read from the environment first, then from `.env` in the
**current working directory**, so always start the backend from `backend/`.

### Create the database schema

The application does not create its tables. Run this once against an empty
database, from `backend/`:

```python
# python -c "..." or a scratch file run from backend/
from database.config.connection_engine import connection_engine, metadata
from database.entities import (chunk, chunking_config, document, prompt,
                               retrieval_config, session, user)  # registers the tables

metadata.create_all(connection_engine)
```

Then add the indexes the structured-query path relies on:

```bash
psql -d <database> -f ../deploy/indexes_sql.sql
```

### Create the first admin account

There is no sign-up and no seed script. Create the first account from a
Python shell in `backend/`; later accounts can be added from the dashboard's
**Admins** page.

```python
from funcs import funcs
funcs.create_admin(username="admin", email="you@upatras.gr",
                   password="choose-a-strong-one", role="admin")
```

`role` is `admin` (everything, including account management) or `editor`
(everything except account management).

### Run it

```bash
uvicorn main:app --reload --port 8001
```

Port 8001 is what the dashboard's dev server proxies to (see below). On
startup the app loads the embedding model, the reranker and the vector index.
With `WARMUP_BLOCKING=false` (the default) the port opens at once and
`GET /health/ready` returns 503 until loading finishes. The first start
downloads the model weights and can take several minutes.

Interactive API docs are at <http://localhost:8001/docs>.

## 2. Admin dashboard

```bash
cd admin_frontend
cp .env.example .env             # VITE_API_BASE=/api, leave it as is
npm install
npm run dev                      # http://localhost:5173
```

The Vite dev server proxies `/api/*` to `http://localhost:8001` (override with
`VITE_API_TARGET`), so the login cookie stays same-origin and CORS does not
apply. Sign in with the account created above.

## 3. Chat widget

```bash
cd chat_frontend
npm install
npm run build                    # -> dist/ece-chat-widget.js
npm run dev                      # serves index.html, a test host page
```

`chat_frontend/index.html` is a stand-in for the WordPress page, with
deliberately hostile CSS. It loads the built bundle from `./dist/`, so rebuild
after each change. It sets `window.ECE_CHAT_API`; point that at your backend
(for example `http://localhost:8001`) and add the page's origin to
`CORS_ORIGIN`. See [Chat widget](chat-widget.md).

## 4. Add some content

1. In the dashboard, open **Documents** and upload a PDF or JSON file with a
   short description of what it contains (the description is used to route
   questions, see [Answering a question](answering.md#2-choose-the-documents)).
2. Wait for its status to become `ready`.
3. Ask a question in **Playground**.

The website and staff data can also be loaded automatically by the
[daily source refresh](source-refresh.md). Set `SOURCE_REFRESH_ON_START=true`
to run it once at startup.
