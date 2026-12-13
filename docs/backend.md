# Backend (FastAPI) Documentation

This section documents the **backend** of the ECE Chatbot: a Python 3.11
application built with **FastAPI**. It explains how the backend is put
together and gives a complete API reference, generated from the docstrings of
every module.

The backend is responsible for:

- signing administrators in and out, with a JWT kept in a cookie and a matching
  row in the `Session` table, so a logout revokes it;
- ingesting uploaded documents: extracting their text, splitting it into chunks
  and indexing them for retrieval;
- answering questions with the retrieval-augmented generation (RAG) pipeline,
  streamed to the browser as server-sent events;
- serving the admin API to the dashboard and the public chat API to the widget,
  with a per-visitor rate limit on the public side;
- refreshing the scraped department website and staff directory once a day.

## Overview

Start with these pages, in this order:

| Page | What it covers |
|---|---|
| [Architecture](architecture.md) | Layers of the backend, where data lives, the data model and a guide to the modules. |
| [Document ingestion](ingestion.md) | How an uploaded file becomes indexed chunks. |
| [Answering a question](answering.md) | The path from a question to a streamed, cited answer. |
| [Daily source refresh](source-refresh.md) | The scheduled scrape of the department website. |
| [HTTP endpoints](api.md) | Every route, who may call it, and what it returns. |
| [Evaluation](evaluation.md) | How answer quality is measured. |

## API Reference

The [backend API reference](reference/backend/index.md) has one page per module,
generated from its docstrings with
[mkdocstrings](https://mkdocstrings.github.io/). The packages are:

- **`main`**: the application entry point: creates the FastAPI app, warms up the
  models and registers the routers.
  [main](reference/backend/main.md)
- **`api`**: the HTTP routes and their request and response models.
  [api.fast_api](reference/backend/api/fast_api.md) ·
  [api.models](reference/backend/api/models.md)
- **`core`**: hybrid retrieval over the corpus, for a single query or several
  paraphrases of it.
  [core](reference/backend/core/index.md)
- **`database`**: settings, the SQLAlchemy engine, the ORM entities, one
  data-access object per table, password hashing and transaction handling.
  [config](reference/backend/database/config/index.md) ·
  [entities](reference/backend/database/entities/index.md) ·
  [daos](reference/backend/database/daos/index.md) ·
  [crypt](reference/backend/database/crypt/index.md) ·
  [helpers](reference/backend/database/helpers/index.md)
- **`doc_parsing`**: document-specific parsers (study guide, timetables, exam
  schedules, scraped JSON) and the registry that picks one by looking inside the file.
  [registry](reference/backend/doc_parsing/registry.md) ·
  [loader](reference/backend/doc_parsing/loader.md) ·
  [records](reference/backend/doc_parsing/records.md)
- **`funcs`**: the business logic between the routes and the data and RAG
  layers: ingestion, chunking, indexing, retrieval rules, structured queries,
  authentication helpers and model loading.
  [funcs.funcs](reference/backend/funcs/funcs.md) ·
  [funcs.indexing](reference/backend/funcs/indexing.md) ·
  [funcs.ingestion](reference/backend/funcs/ingestion.md) ·
  [funcs.utils](reference/backend/funcs/utils.md)
- **`scrape_data`**: scrapers for the department website and staff pages, run
  by the daily refresh.
  [scrape_common](reference/backend/scrape_data/scrape_common.md)

The full module tree is in the navigation, under **API Reference**.
