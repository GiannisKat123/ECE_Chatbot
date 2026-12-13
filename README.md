# ECE Chatbot

A retrieval-augmented (RAG) chatbot for the Department of Electrical and Computer
Engineering, University of Patras. It answers questions in Greek about the
curriculum, courses, exam schedules, timetables, staff and department procedures,
using only the department's own documents, and cites the passages it used.

📖 **Documentation:** <https://gianniskat123.github.io/ECE_Chatbot/getting-started/>

## Where it runs

- **Chat widget** – on the department website, <https://www.ece.upatras.gr/>
  (bottom-right corner of the page, on desktop and mobile).
- **Admin dashboard** – <https://ailallmserver.upatras.gr/>. Access is limited
  to department staff; contact the administrators for an account.

Both applications talk to the same backend.

## Repository layout

| Folder | What it is |
|---|---|
| [`backend/`](backend/) | FastAPI app: document ingestion, the retrieval and answering pipeline, and the admin and public APIs. |
| [`admin_frontend/`](admin_frontend/) | React + TypeScript dashboard where staff upload documents, tune chunking, retrieval and prompts, test questions and manage admin accounts. |
| [`chat_frontend/`](chat_frontend/) | The chat widget bundle embedded in the department's website. |
| [`deploy/`](deploy/) | Dockerfile, Docker Compose file and nginx configuration for deployment. |
| [`docs/`](docs/) | Source of the documentation site (MkDocs). |

## Quick start

Run the whole stack with Docker from the repository root (settings come from a
`.env` file at the root; see
[Configuration](https://gianniskat123.github.io/ECE_Chatbot/configuration/)):

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

The first start downloads about 3 GB of model weights, so the site on port 8090
may take several minutes to come up.

For local development of each part, database setup and creating the first admin
account, see
[Getting started](https://gianniskat123.github.io/ECE_Chatbot/getting-started/)
and [Deployment](https://gianniskat123.github.io/ECE_Chatbot/deployment/).

## Building the documentation

The site is built with MkDocs. Besides the hand-written guides it has a
**Code reference** section, generated from the docstrings of every backend
module and the TSDoc comments of both frontends.

```bash
pip install -r docs/requirements.txt
(cd admin_frontend && npm ci && npm run docs)   # TypeScript reference
(cd chat_frontend && npm ci && npm run docs)
mkdocs serve                                    # http://127.0.0.1:8000
```

Pushing to `main` rebuilds and publishes the site through the `docs` GitHub
workflow.
