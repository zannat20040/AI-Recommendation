# Running everything locally

`make dev` only starts the database containers + the backend — it does not
start the Celery worker or either frontend. This is the full real sequence
to get every service running for local development, plus the gotchas that
have actually bitten this project.

For production deployment (Dokploy/nginx/docker-compose.prod.yml), see
`DEPLOY.md` instead — this doc is dev-mode only.

---

## 1. Prerequisites

- Docker Desktop running (it owns Postgres/Redis).
- `backend/.env` — copy from `backend/.env.example` and fill in real keys
  (Pinecone, Firecrawl, Gemini/Anthropic — see that file's own comments for
  which ones gate which features). `ENVIRONMENT=development` is fine to
  leave as-is; only a real deploy sets `production`.
- `frontend/admin/.env.local` — copy from `.env.local.example`.
- Node installed for both `frontend/admin` and `frontend/widget`
  (`npm install` in each once).
- Python venv for the backend: `backend/.venv` (create it if it doesn't
  exist — `python -m venv .venv` inside `backend/`, then
  `.venv/Scripts/pip install -e .` on Windows or the equivalent activate +
  install on macOS/Linux). **Always run the backend/Celery through this
  venv's own Python, not the system one** — a backend process started
  against the wrong interpreter can end up running without the project's
  real dependencies, and won't be obvious until something fails.

## 2. Start the database containers

```bash
docker compose up -d
```

Starts Postgres and Redis only (`docker-compose.yml`). Confirm with
`docker ps` — both should show `healthy`.

## 3. Start the backend

```bash
cd backend
.venv/Scripts/python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
# macOS/Linux: .venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Verify: `curl http://127.0.0.1:8000/health` — should report `postgres`,
`redis`, and `pinecone` all `"connected": true`. Interactive docs
at `http://127.0.0.1:8000/docs`.

**Never trust `--reload` after a schema/migration change** — kill the
process and start it fresh. `--reload` only re-imports Python modules; it
doesn't re-run `alembic upgrade head` or guarantee a clean state after a
model change.

## 4. Start the Celery worker

```bash
cd backend
.venv/Scripts/celery.exe -A app.worker.celery_app worker --loglevel=info --pool=solo -Q celery,embedding_migration
# macOS/Linux: .venv/bin/celery -A app.worker.celery_app worker --loglevel=info -Q celery,embedding_migration
```

**`--pool=solo` is required on Windows** — Celery's default prefork pool
doesn't work there. Not needed on macOS/Linux, but harmless either way for
this project's task volume. **`-Q celery,embedding_migration` is required**
too (production splits these across two separate workers — see
`docker-compose.prod.yml`'s `celery-worker`/`celery-worker-migration` — but
a single local worker needs both queues explicitly, since a worker with no
`-Q` flag only ever consumes the default `celery` queue, never
`run_embedding_migration_task`'s own `embedding_migration` queue). Confirm
a clean start: the log should show `celery@<host> ready.` and list the real
tasks, including `cutover_university`, `scrape_university`, and
`run_embedding_migration`. It needs Redis reachable (started in step 2) —
that's its only dependency, no separate config.

## 5. Start the admin panel

```bash
cd frontend/admin
npm run dev
```

`http://localhost:3000`. Talks to the backend through its own server-side
proxy (`NEXT_PUBLIC_API_URL` in `.env.local`) — the browser never calls the
backend directly for this app (see `docs/architecture.md` §1).

**Don't run `npm run build` while this dev server is still up on the same
port** — it can corrupt the `.next` directory. Stick to `npx tsc --noEmit`
for a type-check while the dev server is live, or stop the dev server first
if you really need a production build.

## 6. Start the widget

```bash
cd frontend/widget
npx vite
```

`http://localhost:5173`. This is the widget's own dev-preview shell
(`index.html`), not the built `widget.js` — it calls the backend directly
from the browser (`data-api-url` defaults to `http://localhost:8000`; make
sure `ADMIN_CORS_ORIGINS` in `backend/.env` includes `http://localhost:5173`
or every request will fail with a CORS error, not an obvious "wrong URL"
one).

**Vite does not hot-reload changes to `vite.config.ts` itself** — a change
there needs a full restart of this process, not just a browser refresh. If
the widget seems to be running an old build for no visible reason, check
whether the dev server process itself is actually still fresh (`ps`/
Task Manager) before assuming the code is wrong.

## 7. Quick health-check for the whole stack

```bash
docker ps --format "{{.Names}}: {{.Status}}"
curl -s -o /dev/null -w "backend %{http_code}\n" http://127.0.0.1:8000/health
curl -s -o /dev/null -w "admin   %{http_code}\n" http://localhost:3000
curl -s -o /dev/null -w "widget  %{http_code}\n" http://localhost:5173
```

All three HTTP checks should return `200`; all three containers should be
`healthy`; the Celery worker has no HTTP endpoint to curl — check its log
output or `tasklist`/`ps` for the process instead.

## Known gotchas (confirmed real, not hypothetical)

- A backend process accidentally started from the system Python instead of
  `backend/.venv` can appear to work (it may still respond `200` on
  `/health` if the system interpreter happens to have compatible packages
  installed globally) but is not the reproducible, intended environment —
  always verify which interpreter actually started it if something behaves
  unexpectedly.
- `make dev` runs `uvicorn` in the foreground (blocking) — it will not
  return control to your terminal. Run it in a dedicated terminal/background
  job, not expecting it to exit on its own.
- Killing one stray/orphaned process by PID is safe; killing the wrong one
  isn't — always confirm a process's real command line
  (`Get-CimInstance Win32_Process -Filter "ProcessId=<pid>" | Select CommandLine`
  on Windows, `ps -p <pid> -o command` elsewhere) before terminating
  anything you didn't just start yourself.
