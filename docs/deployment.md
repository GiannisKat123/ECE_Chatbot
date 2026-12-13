# Deployment

Production runs two containers built from `deploy/Dockerfile` and described in
`deploy/docker_compose.yml`.

```mermaid
flowchart LR
    internet([Browsers / WordPress site]) -->|":8090"| nginx
    subgraph compose [docker compose]
        nginx["nginx<br/>dashboard SPA<br/>ece-chat-widget.js<br/>/api → web"]
        web["web<br/>gunicorn + 1 uvicorn worker<br/>:8000 (not published)"]
        nginx --> web
    end
    web -->|llm network| qwen["qwen container<br/>vLLM, :8000"]
    web -->|host.docker.internal:5432| pg[(PostgreSQL<br/>on the host)]
    web --- vols[(volumes:<br/>models, indexes, uploads)]
```

## What must exist first

- **PostgreSQL on the host**, with the schema created and
  `deploy/indexes_sql.sql` applied (see
  [Getting started](getting-started.md#create-the-database-schema)). The
  container reaches it at `host.docker.internal:5432`.
- **The vLLM container** serving the LLM, on an external Docker network named
  `llm`. Create the network once with `docker network create llm`; the
  backend reaches the model at `http://qwen:8000/v1`.
- **A `.env` file at the repository root** (not in `deploy/`) with the backend settings (see
  [Configuration](configuration.md)). Compose overrides `DB_HOST`, `DB_PORT`,
  `WARMUP_BLOCKING` and `VLLM_BASE_URL` for the container.
- A GPU for the `web` service (`gpus: all`).

## Build and start

From the **repository root**:

```bash
docker compose -f deploy/docker_compose.yml up -d --build
docker compose -f deploy/docker_compose.yml logs -f web
```

From inside `deploy/` the same works as
`docker compose -f docker_compose.yml up -d --build`. The `-f` is needed
either way, because Compose does not find a file named `docker_compose.yml`
on its own.

Paths in the compose file are relative to `deploy/`: the build context is
`..` (the repository root) and settings come from `../.env`. Do not add
`--project-directory .`, which would move the context above the repository.

!!! note "What goes into the images"
    `.dockerignore` at the repository root keeps every `.env`, key files,
    virtualenvs, `node_modules`, build output, runtime data (index, uploads,
    scraped files), the evaluation harness, docs and `.git` out of the build
    context, which is about 2 MB. Settings reach the container only as
    environment variables from `env_file`, never as a file inside an image.

On the first start `web` downloads about 3 GB of model weights into the
`models` volume. Its health check allows 10 minutes (`start_period`), and
nginx starts only once `web` is healthy, so port 8090 refuses connections
until then. This is expected.

## The images

| Stage | Becomes | Contents |
|---|---|---|
| `admin-build` | (intermediate) | `npm run build` of the dashboard, with `VITE_API_BASE=/api` |
| `chat-build` | (intermediate) | `npm run build` of the widget |
| `backend` | service `web` | Python 3.11, `requirements.txt`, `backend/` |
| `proxy` | service `nginx` | nginx 1.27 + the built dashboard + `ece-chat-widget.js` + `deploy/nginx/default.conf` |

The backend runs gunicorn with:

- **`-w 1`**, exactly one worker: the vector index is owned by one process,
  and a second worker would also load a second ~3 GB copy of the models;
- **`--timeout 900`**, longer than the first-boot model download;
- **`--forwarded-allow-ips *`**, so the client IP comes from nginx's
  `X-Forwarded-For` and the public rate limit works per visitor. Safe only
  because port 8000 is not published.

## nginx

`deploy/nginx/default.conf` serves everything on one origin:

| Path | Goes to |
|---|---|
| `/api/chat/*`, `/api/playground/*` | `web:8000`, prefix stripped, **buffering off** so answers stream |
| `/api/*` | `web:8000`, prefix stripped |
| `/ece-chat-widget.js` | the widget bundle |
| `/assets/*` | fingerprinted dashboard files, cached long |
| everything else | the dashboard (`index.html`) |

Requests for dotfiles (`/.env`, `/.git`) get a 404. Uploads up to 64 MB are
accepted. It listens on 80 inside the container, published on host port
**8090** on two specific addresses (see `ports:` in the compose file). If the
host's addresses change, update them there.

HTTP only for now. To add TLS, add a 443 server block and turn the 80 block
into a redirect; `X-Forwarded-Proto` is already passed to the backend. Then
set `COOKIE_SECURE=true`.

## Volumes

| Volume | Mounted at | Holds |
|---|---|---|
| `models` | `/models` | Hugging Face cache (embedding model, reranker) |
| `indexes` | `/app/vector_indexes` | the vector index |
| `uploads` | `/app/storage/uploads` | uploaded documents |

The **indexes** and **uploads** volumes together with the database are the
system's state; back up all three together. Models can always be downloaded
again.

## Updating

```bash
git pull
docker compose -f deploy/docker_compose.yml up -d --build
```

nginx resolves `web` to an IP once, at startup. If you rebuild only `web`,
restart nginx too, or every `/api` request returns 502:

```bash
docker compose -f deploy/docker_compose.yml up -d --build web
docker compose -f deploy/docker_compose.yml restart nginx
```

## Health checks

- `GET /api/health`: the process is up.
- `GET /api/health/ready`: 200 once models and index are loaded; 503 with the
  failing stage otherwise. Compose uses it as the `web` health check.
