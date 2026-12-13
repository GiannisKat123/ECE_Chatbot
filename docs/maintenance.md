# Maintenance and known gaps

## Routine tasks

| Task | How |
|---|---|
| A new exam schedule or timetable is out | Upload it on **Documents** with a clear description; switch the old one's **use** toggle off or delete it |
| A document's answers look wrong | Open its chunks on **Documents** and check the metadata; look in the log for "produced implausible output" ([why](ingestion.md#the-health-check)) |
| Website or staff changed today | `POST /api/config/source-refresh`, or wait for the nightly run ([details](source-refresh.md)) |
| Changed the embedding model | Reindex every document; the old vectors are incompatible |
| Changed chunking settings | Save with "rebuild all" on **Chunking**, or reindex documents one by one |
| Check health | `GET /api/health/ready`; `docker compose ... logs -f web` |
| Back up | The database, the `indexes` volume and the `uploads` volume, **together** |

## Known gaps

These were found while writing this documentation. Each is a candidate for a
fix.

!!! warning "Images built before the `.dockerignore` was added"
    Until `.dockerignore` existed, `COPY backend/ ./` baked `backend/.env`
    (database password, `SECRET_KEY`, `HF_TOKEN`) into the backend image. If
    any such image was pushed to a registry or shared, rotate those secrets,
    and remove old images and build cache on the server
    (`docker image prune`, `docker builder prune`).

- **No schema creation or migrations.** The app never creates its tables;
  [Getting started](getting-started.md#create-the-database-schema) shows a
  one-off `create_all`. Schema changes to existing databases have to be made
  by hand. Alembic would fix both.
- **No first-admin bootstrap.** The first account has to be created from a
  Python shell.
- **One worker.** The vector index lives in one process, so the API runs a
  single gunicorn worker and public throughput is capped by
  `PUBLIC_MAX_CONCURRENT`. Scaling out needs a shared vector store (e.g.
  pgvector, which `VECTOR_TABLE` was reserved for).
- **HTTP only.** nginx has no TLS server block yet.
- **Runtime data in the repository.** `backend/vector_indexes/` and
  `backend/scrape_data/files/` are tracked by git but are produced at run
  time; the deployed system keeps its own copies in volumes.
- **Scratch files in `backend/`.** `test.py`, `test2.py`…`test4.py`,
  `test.ipynb`, `diagnose_aggregation.py` and the `rag_eval_res*.json` files
  are not part of the app.
- **Frontend READMEs** are still the Vite template; these pages replace them.
- **Scraper depends on the site's theme.** A redesign of www.ece.upatras.gr
  will make the nightly refresh fail safely (data kept, run reported as
  failed) until the selectors in `scrape_data/` are updated.
- **Name order on the website is inconsistent.** Most staff pages print
  "Surname Given-name", some the reverse; the scraper assumes the first.
