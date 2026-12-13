# ECE Chatbot

A retrieval-augmented (RAG) assistant for the Department of Electrical and
Computer Engineering, University of Patras. It answers questions in Greek about
the curriculum, courses, exam schedules, timetables, staff and department
procedures, using only the department's own documents, and cites the passages
it used.

These pages are for the people who run, deploy and extend the system.

## The three parts

| Part | Folder | What it is |
|---|---|---|
| **Backend** | `backend/` | FastAPI app: document ingestion, the retrieval and answering pipeline, the admin and public APIs, and a daily scrape of the department website. |
| **Admin dashboard** | `admin_frontend/` | React + TypeScript app where staff upload documents, tune chunking, retrieval rules and prompts, and test questions. |
| **Chat widget** | `chat_frontend/` | A small React bundle embedded in the department's WordPress site; visitors ask questions here. |

```mermaid
flowchart LR
    visitor([Website visitor]) -->|/chat| nginx
    staff([Department staff]) -->|dashboard| nginx
    nginx[nginx proxy] -->|/api/*| api[FastAPI backend]
    api --> pg[(PostgreSQL<br/>documents, chunks,<br/>users, prompts, config)]
    api --> idx[(Vector index<br/>vector_indexes/)]
    api --> files[(Uploaded files<br/>storage/uploads/)]
    api -->|completions| llm[LLM server<br/>vLLM / Ollama / OpenAI]
    api -->|daily scrape| site[www.ece.upatras.gr]
```

## Where to start

- **Running it locally**: [Getting started](getting-started.md)
- **Every setting in `.env`**: [Configuration](configuration.md)
- **How a document becomes searchable**: [Document ingestion](ingestion.md)
- **How a question becomes an answer**: [Answering a question](answering.md)
- **Production**: [Deployment](deployment.md)
- **What is missing or fragile**: [Maintenance and known gaps](maintenance.md)

### Backend (FastAPI)

- **What the backend does and how its packages fit together**: [Backend overview](backend.md)
- **Layers, data model and module guide**: [Architecture](architecture.md)
- **Every route and who may call it**: [HTTP endpoints](api.md)
- **Every module, class and function**: [Backend API Reference](reference/backend/index.md)

### Frontend (TypeScript)

- **The two apps and how their code is organised**: [Frontend overview](frontend.md)
- **The admin dashboard's pages and code**: [Admin dashboard](admin-dashboard.md) · [API Reference](reference/admin_frontend/index.md)
- **The chat widget on the department website**: [Chat widget](chat-widget.md) · [API Reference](reference/chat_frontend/index.md)

## Building these docs

```bash
pip install -r docs/requirements.txt
(cd admin_frontend && npm ci && npm run docs)   # TypeScript API reference
(cd chat_frontend && npm ci && npm run docs)
mkdocs serve      # preview at http://127.0.0.1:8000
mkdocs build      # static HTML in ./site
```

The Python API reference is generated from the docstrings on every build. Skip
the two `npm` lines and the frontend API reference shows a placeholder page.
