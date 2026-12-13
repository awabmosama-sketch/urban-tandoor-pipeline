# Deploying to Vercel

This project runs on Vercel as a single Python serverless function. `api/index.py`
re-exports the existing FastAPI app (`app.main:app`) and `vercel.json` routes all
paths to it. The hand-built UI is served by the same function at `/ui/`.

## Required environment variables

Set these in the Vercel project (names only; never commit values):

- `DB_BACKEND` — must be `postgres`.
- `DATABASE_URL` — PostgreSQL / Neon URL (see below).
- `ADMIN_TOKEN` — shared admin token; do not leave the default.
- `LLM_PROVIDER` — `gemini`, `groq` or `openai`.
- `GEMINI_API_KEY` / `GROQ_API_KEY` / `OPENAI_API_KEY` — the key for the
  selected `LLM_PROVIDER`.
- `APP_ENV` — e.g. `production`.
- `AUTO_INGEST_ON_STARTUP` — set to `false` on Vercel (see below).
- `EMBEDDING_PROVIDER` — `fake` for the demo, or `openai` with a key.
- Optional overrides: `GEMINI_MODEL`, `GEMINI_BASE_URL`, `GEMINI_TIMEOUT_S`,
  `GROQ_MODEL`, `GROQ_BASE_URL`, `OPENAI_MODEL`, `OPENAI_BASE_URL`,
  `LLM_TIMEOUT_S`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`, `CHUNK_SIZE`,
  `CHUNK_OVERLAP`, `ADMIN_JOB_MAX_HISTORY`.

MongoDB variables (`MONGODB_URI`, `MONGODB_DB`, `MONGODB_TIMEOUT_MS`) are only
needed if you switch `DB_BACKEND` back to `mongodb`.

## Database: PostgreSQL / Neon (pooled URL)

Use a Neon **pooled** connection string (the host name contains `-pooler`).
Vercel starts many short-lived function instances; a direct (unpooled) Neon
connection will exhaust the free-tier connection limit.

```env
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@ep-...-pooler.REGION.aws.neon.tech/DB?ssl=require
```

- The app already sets `pool_pre_ping=True`, `pool_size=5`, `max_overflow=2`
  and `pool_recycle=300` in `app/backends/postgres/database.py`.
- Use `?ssl=require`. The asyncpg driver accepts `ssl`, not libpq's
  `sslmode`; a URL with `sslmode=require` is passed through verbatim and can
  fail. The README and `.env.example` use `ssl=require` for the same reason.
- Schema creation (`SQLModel.metadata.create_all`) and JSON ingestion are
  idempotent. Run the one-time load locally before deploying:

```bash
DB_BACKEND=postgres DATABASE_URL='postgresql+asyncpg://...pooler...?ssl=require' uv run utg-ingest
```

**Follow-up (known):** the PostgreSQL engine is created at module import time
(`app/backends/postgres/database.py:32`), not per request. This is acceptable on
serverless only because each function instance gets its own engine; the pooled
Neon URL is therefore mandatory. A later refactor should move engine creation
behind lazy initialisation.

## Auto-ingest is disabled on Vercel

`app/services/auto_ingest.py` refuses to start the background watcher when the
`VERCEL` environment variable is present and logs:

```text
[auto-ingest] watcher disabled on Vercel (VERCEL=1); data must be pre-ingested.
```

Serverless instances are frozen after each response, so a watcher cannot run
reliably. Data must be **pre-ingested** into Neon before/at deploy. Also set
`AUTO_INGEST_ON_STARTUP=false`: the boot path in `app/main.py` still calls
`run_at_startup()`, and on a read-only function filesystem it is best skipped.
The watcher code is not deleted; it runs normally whenever `VERCEL` is unset
(local development and tests).

## Deploy from the Vercel dashboard

Import the GitHub repository as a new Vercel project, leave the framework
preset as "Other", set the environment variables above for Production (and
Preview if desired), then press **Deploy**. Vercel installs `requirements.txt`,
builds `api/index.py`, and serves all routes through it. Redeploy from the
dashboard after pushing new commits.

## What is not supported on Vercel

- The auto-ingest **watcher** (guarded off; pre-ingest instead).
- **Admin refresh** (`POST /api/v1/admin/refresh/*`): it re-exports JSON into
  `data/`, which is read-only except `/tmp`, and its job store is in-memory per
  instance.
- **Persistent background jobs / scheduled tasks**: in-memory job state and
  `asyncio` tasks do not survive a function freeze.
- **Long-lived database connections/pools**: each instance has its own pool;
  use Neon's pooled URL.
- **File writes outside `/tmp`**: any workflow that writes under the repo
  (`data/json`, exports) will fail.
- In-memory ingest locking (`app/services/ingest_lock.py`) is per instance, so
  concurrent multi-instance ingestion is not coordinated.
