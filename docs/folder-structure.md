# Folder Structure

Referenced from CLAUDE.md. Don't restructure without discussion.

```
/
├── CLAUDE.md
├── Makefile                  # dev / test / migrate / lint targets
├── docker-compose.yml        # local Postgres + Redis + Mongo
├── docs/                     # schema.sql, gotchas.md, design-tokens.md, this file
├── backend/                  # FastAPI app
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── .env.example          # copy to backend/.env
│   ├── app/
│   │   ├── main.py           # FastAPI app factory + lifespan
│   │   ├── worker.py         # Celery app + task entrypoints (thin wrappers over services)
│   │   ├── core/             # config (pydantic-settings), shared clients (PG/Redis/Pinecone)
│   │   ├── services/         # business logic (no FastAPI imports except models)
│   │   └── api/routes/       # routers, one module per resource
│   ├── migrations/           # Alembic (async env, wired to app settings)
│   └── tests/                # pytest; every endpoint gets a test in the same PR
└── frontend/                 # (planned) Next.js apps
    ├── admin/                # admin panel
    └── widget/               # student widget
```

Conventions:
- Routers live in `app/api/routes/` and are included in `app/main.py`.
- Connection lifecycles are owned by `app/core/clients.py` (created/closed in the FastAPI lifespan, exposed on `app.state.clients`).
- Business logic goes in `app/services/`; routes stay thin.
