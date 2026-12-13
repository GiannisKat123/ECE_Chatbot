# Architecture overview

## Repository layout

```text
ECE_Chatbot/
├── backend/                 FastAPI application (Python 3.11)
│   ├── main.py              app, CORS, health checks, startup/shutdown
│   ├── api/                 HTTP routes (fast_api.py) and request/response models
│   ├── core/                retrieval pipelines (hybrid, multi-query, graph)
│   ├── funcs/               business logic: ingestion, answering, refresh, ...
│   │   └── rag/             model loading, vector store, rule engine
│   ├── doc_parsing/         document-specific parsers and the parser registry
│   ├── database/            settings, engine, ORM entities, DAOs, transactions
│   ├── scrape_data/         website and staff scrapers (+ last scraped files)
│   ├── rag_eval/            offline evaluation harness
│   ├── vector_indexes/      persisted vector index (runtime data)
│   └── storage/uploads/     uploaded documents (runtime data)
├── admin_frontend/          React + TypeScript admin dashboard (Vite)
├── chat_frontend/           React + TypeScript embeddable chat widget (Vite)
├── deploy/                  Dockerfile, docker_compose.yml, nginx config, SQL indexes
├── docs/                    this documentation
└── mkdocs.yml
```

## Layers of the backend

```mermaid
flowchart TB
    api["api/fast_api.py<br/>validate, map errors to HTTP codes,<br/>schedule background work"]
    funcs["funcs/funcs.py<br/>use cases, one transaction each"]
    indexing["funcs/indexing.py<br/>the bridge between database and retrieval"]
    rag["funcs/rag/ + core/<br/>models, vector store, retrievers"]
    db["database/<br/>entities + DAOs"]
    parse["funcs/ingestion.py + doc_parsing/<br/>file → chunks"]
    api --> funcs
    funcs --> db
    funcs --> indexing
    funcs --> parse
    indexing --> rag
    indexing --> db
```

- **Routes stay thin.** `api/fast_api.py` validates input, translates errors
  into status codes and schedules background tasks; the logic is in `funcs/`.
- **Transactions** come from the `@transactional` decorator
  (`database/helpers/transaction_management.py`). A function gets a session,
  joins an outer one if there is one, and commits or rolls back at the
  outermost level.
- **`funcs/indexing.py` is the only module that knows both** the database
  (documents, chunks) and the retrieval layer (nodes, index). Nothing in
  `funcs/rag/` or `core/` knows about documents or sessions.

## Where the data lives

| Store | Contents | Notes |
|---|---|---|
| PostgreSQL | users, login sessions, documents, chunks, prompts, chunking and retrieval config | Chunk metadata is `JSONB` and is queried directly for counting and listing questions |
| `INDEX_DIR` (`vector_indexes/`) | the LlamaIndex vector store (`docstore.json`, `default__vector_store.json`, ...) | Held in memory by the API process and rewritten to disk on each change |
| `UPLOAD_DIR` (`storage/uploads/`) | the original files, named `<document id>.<ext>` | Needed to reindex |
| `DOC_CACHE_DIR` | Docling conversions, keyed by file SHA-256 | Safe to delete; rebuilt on demand |
| HF cache (`/models` in Docker) | embedding and reranker weights | About 3 GB |

!!! important "One process owns the index"
    The vector index is an in-memory object owned by the API process and
    persisted from memory. A second process writing to `INDEX_DIR` would be
    overwritten and never seen by the running API. This is why production runs
    gunicorn with exactly **one worker**, and why the daily scrape runs
    **inside** the API process instead of as a cron job.

## Data model

```mermaid
erDiagram
    User ||--o{ Session : "logs in"
    Document ||--o{ DocumentChunk : "split into"
    User {
        uuid id
        text user_name
        text password "hashed"
        text role "admin | editor"
        text email
    }
    Session {
        uuid id
        uuid user_id
        text session_token
        bool revoked
        timestamptz expires_at
    }
    Document {
        uuid id
        text name
        text index_name
        text type
        text link
        text description "used to route questions"
        text storage_path
        text checksum
        bool selected "included in retrieval"
        text status "pending | processing | ready | failed"
        text error_message
        int n_chunks
    }
    DocumentChunk {
        uuid id
        uuid document_id
        int chunk_id
        text node_id "id in the vector index"
        text text
        jsonb chunk_metadata "kind, semester, date, course_code, ..."
    }
    Prompt {
        uuid id
        text type
        text context "the template"
    }
    Chunking_Config {
        uuid id
        int max_num
        int min_num
        int overlap
        text strategy "char | token"
    }
    Retrieval_Config {
        uuid id
        text preset
        jsonb rules
    }
```

Table names are as written above (`"Document"`, `"DocumentChunk"`,
`"Chunking_Config"`, ...), so quote them in SQL.

## Module guide

| Module | Responsibility |
|---|---|
| `funcs/ingestion.py` | Route a file to a parser and turn its records into chunks |
| `funcs/chunk_creation.py`, `extract_file_contents.py` | General-purpose chunker and text extraction |
| `doc_parsing/registry.py` | Pick a parser by looking inside the document |
| `doc_parsing/parsers/*` | Exam schedules, weekly and course timetables, study guide, regulation tables, staff and website JSON |
| `doc_parsing/loader.py` | One cached Docling conversion per file |
| `funcs/indexing.py` | Build nodes, write and delete them in the index, run `answer()` |
| `funcs/rag/store.py` | The vector index: load, persist, add, delete |
| `funcs/rag/load_models.py` | LLM, embedding model and reranker |
| `core/rag_architecture.py` | Hybrid retriever (dense + BM25 + kind pools, RRF) |
| `core/multi_query_rag_architecture.py` | Paraphrase-and-fuse retrieval; optional LangGraph flow |
| `funcs/doc_router.py` | Choose candidate documents per question from their descriptions |
| `funcs/rules.py`, `funcs/rag/rule_engine.py` | Admin-editable retrieval rules and where they apply |
| `funcs/aggregation.py`, `funcs/structured.py` | Count, list and superlative questions answered from the database |
| `funcs/privacy.py` | Refuse bulk requests for personal contact details |
| `funcs/conflicts.py`, `funcs/missing_entity.py` | Warn the model about disagreeing sources and unknown people |
| `funcs/source_refresh.py` | Daily scrape-and-reindex of the website and staff |
| `funcs/warmup.py` | Load models at startup; state behind `/health/ready` |
| `funcs/utils.py` | Tokens, cookies and the `require_staff` / `require_admin` guards |
