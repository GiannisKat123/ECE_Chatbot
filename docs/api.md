# HTTP API

The backend is a FastAPI app. With the backend running, the full interactive
schema is at `/docs` (Swagger UI) and `/openapi.json`. This page is the map.

In production nginx serves the API under `/api` and strips the prefix, so
`/api/documents` reaches the route `/documents`.

## Authentication

Staff sign in with `POST /auth/login` (`{"username", "password"}`). The
response sets an **httpOnly cookie** named `token`, which every protected
route reads. `POST /auth/logout` revokes the session; `GET /auth/me` returns
the signed-in user.

| Guard | Who |
|---|---|
| none | anyone |
| staff | users with role `admin` or `editor` |
| admin | users with role `admin` |

Guards are set on the router, so any route added to a router inherits its
protection.

## Routes

| Method | Path | Guard | Purpose |
|---|---|---|---|
| GET | `/health` | none | Liveness: the process is up |
| GET | `/health/ready` | none | Readiness: 503 until the models and index are loaded, with a per-stage breakdown |
| POST | `/auth/login` | none | Sign in, sets the cookie |
| POST | `/auth/logout` | none | Sign out |
| GET | `/auth/me` | staff | Current user |
| GET | `/documents` | staff | List documents (`?index_name=` to filter) |
| POST | `/documents` | staff | Upload (multipart: `file`, `name`, `index_name`, `link`, `description`, `selected`). 201, then indexed in the background |
| GET | `/documents/{id}` | staff | One document (poll this for `status`) |
| PATCH | `/documents/{id}` | staff | Edit `name`, `index_name`, `link`, `description` |
| PATCH | `/documents/{id}/selected` | staff | Include in or exclude from retrieval: `{"selected": bool}` |
| POST | `/documents/{id}/reindex` | staff | Chunk and embed again (202) |
| GET | `/documents/{id}/chunks` | staff | The document's chunks and their metadata |
| DELETE | `/documents/{id}` | staff | Delete document, chunks, vectors and file |
| GET | `/prompts` | staff | All prompt templates |
| GET | `/prompts/{type}` | staff | One template |
| PUT | `/prompts` | staff | Create or replace a template: `{"type", "context"}` |
| GET / PUT | `/config` | staff | Chunking settings |
| GET / PUT | `/config/retrieval` | staff | Retrieval rules |
| GET | `/config/retrieval/presets` | staff | Built-in rule presets |
| GET | `/config/extractors` | staff | Which conversion tools are installed (Docling, pdfplumber, pdftotext) |
| GET | `/config/source-refresh` | staff | Refresh schedule, state and last report |
| POST | `/config/source-refresh` | staff | Start a refresh now (202; 409 if running) |
| GET | `/playground/sources` | staff | Chunk count per source name |
| POST | `/playground/query` | staff | Answer a question (JSON) |
| POST | `/playground/query/stream` | staff | Answer a question (SSE) |
| GET | `/admins` | admin | List accounts |
| POST | `/admins/` | admin | Create an account: `username`, `email`, `password` (min. 12 characters), `role` |
| DELETE | `/admins/{username}` | admin | Delete an account |
| POST | `/chat/query` | none | Public answer (JSON) |
| POST | `/chat/query/stream` | none | Public answer (SSE) |

## Playground requests

```json
{
  "question": "Πότε εξετάζεται το μάθημα Ψηφιακή Επεξεργασία Σήματος;",
  "history": [],
  "where": {"kind": "exam"},
  "top_n": 10
}
```

`where` is an optional exact-match metadata filter applied before retrieval;
`top_n` overrides the number of passages kept after reranking.

## Public chat

```json
{
  "question": "Ποιες είναι οι ώρες γραφείου του κ. Αντωνακόπουλου;",
  "history": [
    {"role": "user", "text": "..."},
    {"role": "assistant", "text": "..."}
  ]
}
```

Limits: question 1–1000 characters; at most 10 history messages of up to 4000
characters each (422 otherwise).

| Status | Meaning |
|---|---|
| 429 | The client IP used up `PUBLIC_RATE_LIMIT` requests in the window |
| 503 | `PUBLIC_MAX_CONCURRENT` answers are already being generated |

The client IP comes from `X-Forwarded-For`, set by nginx. Without the proxy
header every visitor would share one rate-limit bucket.

## Streaming (Server-Sent Events)

The `/stream` endpoints answer with `text/event-stream`. Events arrive in this
order:

```text
event: status    {"state": "searching"}          (optional)
event: sources   {"sources": [...]}              the passages used
event: token     {"text": "..."}                 repeated, one per chunk of the answer
event: done      {}
```

On failure an `error` event with `{"detail": "..."}` replaces the rest. nginx
has a dedicated location for `/api/chat` and `/api/playground` with buffering
turned off; without it the answer would arrive in one piece at the end.

## Errors

- Validation errors: **422** with FastAPI's standard body.
- Any unhandled database error: **503** `{"detail": "A database error occurred"}`;
  the details are logged, never returned.
