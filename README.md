# BitPolito Academy

[![CI](https://github.com/BitPolito/bitcoin-academy/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/BitPolito/bitcoin-academy/actions/workflows/ci.yml)

Educational platform for Bitcoin study built at BitPolito. Upload slides, PDFs, or textbooks and interact with them through eight study actions: **explain**, **summarize**, **retrieve**, **open\_questions**, **quiz**, **oral**, **derive**, **compare**.

Everything runs locally — no external API keys needed. The retrieval pipeline uses QVAC dense search (GTE-Large FP16) combined with BM25, cross-encoder reranking, MMR diversity, and optional Qwen3-4B for answer generation. A Redis cache reuses the answer when the same question is asked again.

---

## Requirements

| Dependency | Version |
|---|---|
| Node.js | ≥ 22.17 |
| Python | 3.11 |
| uv | latest |
| Redis | ≥ 7 |

Redis is optional in development but required in production for background ingestion, answer cache, token blacklist, and account lockout. SQLite is used in development — no PostgreSQL setup needed.

**Windows:** use `start.ps1` instead of `start.sh` (see [Windows Quick Start](#windows-quick-start) below), or use [Docker](#docker-full-stack) which works the same on all platforms.

**Disk and RAM:** plan for ~4 GB of disk (embedding model ~670 MB + Qwen3-4B ~2.5 GB, downloaded on first run) and at least 12 GB RAM for the whole app in Docker (~6 GB of it for the AI models). 16 GB is more comfortable. Docker Desktop has a memory limit of its own: raise it to match.

If you're on a machine with less than 12 GB, set `QVAC_LLM_ENABLED=false`. The system will run in retrieval-only mode (~670 MB total): all study actions still return source passages, but there's no prose generation.

Each model also runs one warmup inference right after loading, so the first real question isn't the one paying for KV-cache allocation and similar first-call overhead — this adds a few seconds to startup (`QVAC_WARMUP_ENABLED=false` to skip it).

---

## Quick Start

Uses SQLite — no Postgres or Redis needed to try the platform.

```bash
# 1. Copy env files (defaults work as-is for a local demo)
cp services/ai/.env.example services/ai/.env
cp apps/web/.env.example     apps/web/.env.local

# 2. First-time setup and start all services
./start.sh --setup
```

`--setup` installs dependencies, initialises the SQLite database, and creates the demo accounts.
After that, `npm run dev` from the repository root starts everything (it runs `./start.sh`; on
Windows use `.\start.ps1`). The models start loading together with the site, and Ctrl+C stops all
the services.

On the first run QVAC downloads the embedding model (~670 MB) — expect 2–5 minutes before the
chat becomes available. You can monitor progress with:

```bash
tail -f .logs/qvac.log
```

Open **http://localhost:3000** and log in:

| Role | Email | Password |
|---|---|---|
| Admin | `admin@bitpolito.it` | `DevAdmin@2024!Secure` |
| Student | `student@bitpolito.it` | `DevStudent@2024!Learn` |

> **Document ingestion** (uploading PDFs/slides) works out of the box in development: when `REDIS_URL` is unset, the API runs ingestion in-process as a FastAPI `BackgroundTask` (`app/api/documents_api.py`). Redis and the ARQ worker are optional in development (and required in production — see `infra/docker-compose.yml`).

### With Redis + ARQ (optional)

To run document ingestion through the Redis queue and ARQ worker locally (matching production):

1. Start Redis via Docker Compose (maps port `6379`):
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.override.yml up -d redis
   ```
2. Set `REDIS_URL=redis://localhost:6379` in `services/ai/.env`.
3. Start the stack with `./start.sh` (or `.\start.ps1` on Windows), or run the worker manually:
   ```bash
   cd services/ai && uv run --no-sync arq app.workers.arq_worker.WorkerSettings
   ```

`./start.sh` and `.\start.ps1` automatically start the ARQ worker only when `REDIS_URL` is set; Redis itself must already be running.

---

## Windows Quick Start

**Prerequisites:** [Node.js ≥ 22](https://nodejs.org), [Python 3.11](https://python.org/downloads), [uv](https://docs.astral.sh/uv/getting-started/installation/)

Open **PowerShell** (not cmd) in the project root. If you get an execution-policy error, run once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

Then:

```powershell
# 1. Copy env files
Copy-Item services\ai\.env.example  services\ai\.env
Copy-Item apps\web\.env.example     apps\web\.env.local

# 2. First-time setup and start all services
.\start.ps1 -Setup
```

This opens three separate PowerShell windows (frontend, backend, QVAC). Close them to stop all services. Subsequent runs: `.\start.ps1`.

> **Alternative:** [Docker Desktop](https://docs.docker.com/desktop/install/windows-install/) (requires WSL2) gives you the exact same stack with a single command — see [Docker (full stack)](#docker-full-stack).

---

## Docker (full stack)

Runs Postgres, Redis, QVAC, API, frontend, and Caddy reverse proxy as containers.

```bash
# Copy env files
cp services/ai/.env.example services/ai/.env
cp apps/web/.env.example     apps/web/.env.local

# Start (dev mode — hot reload, ports exposed)
docker compose -f infra/docker-compose.yml -f infra/docker-compose.override.yml up --build
```

> **First run:** QVAC downloads the embedding model and, unless generation is disabled, the
> Qwen model over HTTPS (~3.2 GB total). The site starts
> meanwhile, and the study page says that the models are loading. The background worker waits
> until QVAC reports ready, so uploaded documents stay queued until then.
> The default QVAC healthcheck grace period is four hours for slow connections.
> Set `QVAC_HEALTH_START_PERIOD` in `infra/.env` to change it. If uploads stay
> queued, check `docker compose -f infra/docker-compose.yml logs qvac arq-worker`.
> If the worker is stopped, run
> `docker compose -f infra/docker-compose.yml up -d arq-worker`
> (include your usual Compose override files, if any).
> View progress with `docker compose -f infra/docker-compose.yml -f infra/docker-compose.override.yml logs -f qvac`.
> If the download is interrupted, rerun the startup command with the same Compose project
> and model volume. If you already cached the default models via the QVAC registry, set
> `QVAC_MODEL_TRANSPORT=registry` in `infra/.env` to reuse that cache.

| Service | URL |
|---|---|
| Frontend | http://localhost:3000 |
| Backend API | http://localhost:8000 |
| Reverse proxy (Caddy) | http://localhost:80 |
| QVAC service | http://localhost:3001 |
| Swagger UI | http://localhost:8000/docs |

The dev command opens Postgres, Redis and QVAC to this computer only, and the frontend and the API to
the network. Do not use it on a server.

Production base only (no dev overrides). On a server always name the file, as here: a plain
`docker compose up` inside `infra/` loads the development overrides too.
```bash
cp .env.example infra/.env   # then set your own values
docker compose -f infra/docker-compose.yml up --build
```

The production base needs `SECRET_KEY`, `NEXTAUTH_SECRET`, `POSTGRES_PASSWORD` and `DATABASE_URL`
in `infra/.env`, with values of your own: the API and the web app do not start with the
published defaults. See `.env.example`.

The site is then at http://localhost, where Caddy is the only entrance. To use another address, set
`NEXT_PUBLIC_API_BASE_URL`, `NEXTAUTH_URL`, `CORS_ORIGINS` and `ALLOWED_HOSTS` in `infra/.env` before
the build, and the domain in `infra/Caddyfile`.

The production base does not publish the QVAC port: only the API reaches it, over the Compose
network. The dev command above (with `docker-compose.override.yml`) maps it to `localhost:3001`,
for example to run the backend natively against the QVAC container.

### Server with an NVIDIA GPU

Linux x86-64 only. Without these steps the same stack runs on the CPU.

1. Install the NVIDIA driver, version 580 or later (the models use CUDA 13), and check it with
   `nvidia-smi`.
2. Install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html),
   then connect it to Docker:
   ```bash
   sudo nvidia-ctk runtime configure --runtime=docker
   sudo systemctl restart docker
   docker run --rm --gpus all ubuntu nvidia-smi   # must show the card
   ```
3. Prepare `infra/.env` as for the production base, then start with both files:
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.gpu.yml up -d --build
   ```
4. Check that the model is on the card. The log must say `the LLM runs on: gpu`, and `nvidia-smi`
   must show the memory in use:
   ```bash
   docker compose -f infra/docker-compose.yml -f infra/docker-compose.gpu.yml logs qvac | grep "runs on"
   ```

If the log says `cpu`, the container does not see the driver: repeat the last command of step 2. The
runtime does not report a GPU that it cannot use.

This setup has not run on a real card yet (#473).

---

## Configuration

```bash
cp services/ai/.env.example services/ai/.env
cp apps/web/.env.example     apps/web/.env.local
```

Docker Compose reads its own variables from `infra/.env`, next to the Compose files, and from nowhere else. In development every variable has a default. See [`.env.example`](.env.example).

Set `ENVIRONMENT=development` to enable Swagger UI and relaxed CORS.

### Email variables

Users who forget their password receive a link by email. Any SMTP service works. In Docker set
these in `infra/.env`.

| Variable | Default | Description |
|---|---|---|
| `SMTP_HOST` | unset | SMTP server. Without it, or without `SMTP_FROM`, password recovery is off |
| `SMTP_PORT` | `587` | `465` uses TLS from the start, any other port STARTTLS |
| `SMTP_USER`, `SMTP_PASSWORD` | unset | Credentials, if the server asks for them |
| `SMTP_FROM` | unset | Sender address |
| `WEB_URL` | `http://localhost:3000` | Address of the web app in the links. In Docker it is `NEXTAUTH_URL` |

### RAG variables

| Variable | Default | Description |
|---|---|---|
| `QVAC_SERVICE_URL` | `http://localhost:3001` | URL of the QVAC Node.js service |
| `QVAC_MODEL_TRANSPORT` | `https` in Docker, `registry` otherwise | Source for the default model downloads; HTTPS uses pinned copies of the same models |
| `QVAC_EMB_SRC` | unset | Optional override of the embedding model source |
| `QVAC_HEALTH_START_PERIOD` | `4h`, set in `infra/.env` | Grace period for the QVAC healthcheck while models download and load |
| `QVAC_INGEST_DIR` | `./qvac_ingest` | Where the pipeline writes JSONL files for QVAC |
| `QVAC_STALL_TIMEOUT` | `600`, set in `infra/.env` | Seconds without a token after which the QVAC service gives up on a generation and ends its process, which Docker starts again; raise it if long prompts fail on slow hardware |
| `QVAC_HOST` | `127.0.0.1`; `0.0.0.0` in the Docker image | Address the QVAC service listens on. It has no sign-in: never open it to a network you do not trust |
| `QVAC_ALLOWED_HOSTS` | `localhost,127.0.0.1,qvac`, set in `infra/.env` | Names, without the port, by which the QVAC service can be called. Add the name used in `QVAC_SERVICE_URL` if it is another one |
| `QVAC_INGEST_TIMEOUT` | `3600` | Seconds to index one document, without the wait behind the others |
| `RAG_TOP_K` | `5` | Chunks passed to the LLM after reranking |
| `RAG_RETRIEVE_K` | `20` | Candidates fetched from the dense + sparse pool |
| `RAG_MAX_CONTEXT_TOKENS` | `6000` | Token budget for context blocks |
| `RAG_MAX_EVIDENCE` | `6` | Max evidence chunks returned by the study endpoint |
| `RAG_HYDE` | `true` | Hypothetical Document Embedding query expansion |
| `RAG_QUERY_REWRITE` | `false` | Rewrite the raw question into a dense retrieval query |
| `RAG_COMPRESS_CONTEXT` | `false` | Trim each passage to relevant sentences before the LLM |
| `RAG_CONTEXTUAL_CHUNKS` | `false` | Prepend an AI-generated context prefix at ingest time |
| `RAG_SEMANTIC_CACHE` | `true` | Reuse the stored answer when the same question is asked again (requires Redis) |
| `RAG_CACHE_TTL_SECONDS` | `86400` | Cache entry lifetime (24 h) |
| `USE_DOCLING` | `false` | Use Docling for PDF parsing instead of pymupdf4llm |
| `QUIZ_PASSING_SCORE` | `70` | Score, in percent, to pass the quizzes and chapter tests generated from now on |

Full list: [`services/ai/.env.example`](services/ai/.env.example).

---

## Upgrading to v1.0

For an installation that already has courses, with Docker:

1. Make a copy of the database and of the volumes with the uploaded files.
2. In `infra/.env` set your own `SECRET_KEY`, `NEXTAUTH_SECRET`, `POSTGRES_PASSWORD`, `DATABASE_URL`
   and `ALLOWED_HOSTS` (the address of the site). The app does not start in production with the
   example secrets and password. PostgreSQL
   reads `POSTGRES_PASSWORD` only when it creates the database, so change the password there first,
   with `ALTER USER`.
3. Run `docker compose -f infra/docker-compose.yml down` once, then start the new version with
   `docker compose -f infra/docker-compose.yml up -d --build`.
4. In every course press "Reindex all" and wait until all documents are ready. Until then the search
   finds passages by keyword only, and the page does not say so. On a CPU a book can take an hour.
5. Generate new outlines and lessons only after that.

Only enrolled students can read a course now. Students with progress, quiz attempts or a certificate
stay enrolled. For the others the teacher opens "Students" in the course, chooses "With the link" and
sends them the link.

The earlier version does not start on the new database. To go back, restore the copies of step 1 and
empty the Redis cache.

## Testing

```bash
# Backend (pytest)
cd services/ai
uv sync --locked --extra dev        # install exactly the committed lock
uv run --no-sync pytest             # all tests
uv run --no-sync pytest tests/unit/
uv run --no-sync pytest tests/integration/

# RAG evaluation suite (the single authoritative retrieval benchmark)
uv run --no-sync python ../../scripts/fetch_rag_corpus.py               # open corpus -> tests/data/corpus/ (git-ignored)
uv run --no-sync python tests/test_rag.py --metrics-only --output after.json   # technical set (41 queries)
uv run --no-sync python tests/test_rag.py --query "What is a UTXO?"           # single query

# Frontend
cd apps/web && npm test

# QVAC service
cd workers/qvac-service && npm test
```

`services/ai/tests/test_rag.py` is the only supported way to evaluate retrieval quality. It scores each query PASS / WARN / FAIL by retrieval confidence (top citation score >= 0.35 is PASS; retrieval not used is FAIL). Two query sets: `--set technical` (default, 41 protocol queries from `tests/data/rag_golden_technical.json`) runs against *Mastering Bitcoin* 3rd edition (CC BY-SA 4.0), downloaded and checksum-verified by `scripts/fetch_rag_corpus.py`. Upload `tests/data/corpus/mastering-bitcoin-3e.docx` to a course and run with QVAC on. `--set bitcoin-standard` (35 queries) needs *The Bitcoin Standard*, a copyrighted book: it is local-only and must never be committed. Use `--metrics-only` for any report you commit or share, since it omits answers and corpus snippets. The committed baseline is `tests/data/rag_baseline_technical.json`: run the suite on your branch and compare the summary and per-query `top_score` against it.

CI runs on every push and pull request to `master` via GitHub Actions (`.github/workflows/ci.yml`). See [`AGENTS.md`](AGENTS.md) for the contribution workflow.

Python dependency changes are explicit: edit `pyproject.toml`, run `uv lock`, review and commit
the resulting `uv.lock`, then run `uv sync --locked --extra dev`. CI rejects a stale lockfile
instead of resolving dependencies implicitly. The backend image still installs with pip and the
CPU-only torch build, because `uv.lock` resolves the CUDA wheels on Linux (#175).

---

## Docs

| Document | Contents |
|---|---|
| [`docs/overview.md`](docs/overview.md) | Vision, product scope, architecture, technical principles |
| [`docs/specifications.md`](docs/specifications.md) | Functional requirements with implementation status |
| [`AGENTS.md`](AGENTS.md) | Contribution workflow — branching, PRs, CI, merge rules |

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `localhost:3000` — connection refused | Services not started, or `.env.local` missing | Run the two `cp` commands in Quick Start, then `./start.sh` (or `./start.sh --setup` on first run) |
| Port 3000 occupied by a stale process | Previous run exited without cleanup | `./start.sh` kills stale processes automatically; if running manually: `kill $(lsof -ti :3000)` |
| Study page says "The AI models are loading" | QVAC is downloading or loading its models | Wait: the message disappears by itself. `curl http://localhost:3001/health` shows the state of each model, `.logs/qvac.log` the download progress |
| Study page says "The AI models could not be loaded" | A model failed to load, often an interrupted download | QVAC retries every 30 seconds; the reason is in `.logs/qvac.log` (in Docker, the `qvac` container log). Models are cached in `~/.qvac/models` (the `qvac_models` volume in Docker) after the first successful download |
| `/health` returns `database: disconnected` | `DATABASE_URL` missing or wrong | Check `services/ai/.env`; confirm PostgreSQL is running (or use the SQLite default for dev) |
| Document stuck in `processing` forever | Without `REDIS_URL`: in-process background task failed. With `REDIS_URL`: ARQ worker not started, or Redis lost the queued job. If Redis is unreachable when a job is requested, the API logs a warning and runs it in-process | Without `REDIS_URL`: check `.logs/backend.log` for errors. With `REDIS_URL`: start Redis (`docker compose -f infra/docker-compose.yml -f infra/docker-compose.override.yml up -d redis`), then start the ARQ worker (`./start.sh` / `.\start.ps1` or `cd services/ai && uv run --no-sync arq app.workers.arq_worker.WorkerSettings`) |
| A document ends with "The keyword index of this course is damaged" | `<course id>_corpus.json` in `QVAC_INGEST_DIR` was left half written by an earlier version or a disk fault | First delete `<course id>_corpus.json` and `<course id>_bm25.pkl`, then press "Reindex all" on the course page. Lessons built on those documents are marked as changed |
| Frontend CORS error | `CORS_ORIGINS` missing the frontend origin | Add the frontend URL to `CORS_ORIGINS` in `services/ai/.env` |
| Chat returns "The search service is not available" | QVAC service not running | `cd workers/qvac-service && node src/server.js` |
| SSR API calls fail in Docker (`ECONNREFUSED localhost:8000`) | Next.js server-side calls resolve to the wrong host | `infra/docker-compose.yml` sets `API_BASE_URL=http://api:8000/api` for SSR; make sure the web container env is current |
| `start.sh` fails on Windows | bash not available | Use `.\start.ps1` in PowerShell, or run Docker (works on all platforms) |
| `execution of scripts is disabled` (PowerShell) | Execution policy blocks unsigned scripts | `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned` |

---

## License

MIT
