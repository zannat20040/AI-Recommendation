# Folder Structure

Referenced from CLAUDE.md. Don't restructure without discussion.

```
/
├── CLAUDE.md
├── Makefile                  # dev / test / migrate / lint targets
├── docker-compose.yml        # local Postgres + Redis + Mongo
├── docs/                     # schema.sql, roadmap.md (§9 has the "gotchas" list), design-tokens.md, this file
├── backend/                  # FastAPI app
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── .env.example          # copy to backend/.env
│   ├── app/
│   │   ├── main.py           # FastAPI app factory + lifespan
│   │   ├── worker.py         # Celery app + task entrypoints (thin wrappers over services)
│   │   ├── core/             # config (pydantic-settings), shared clients (PG/Redis/Pinecone)
│   │   ├── services/         # business logic (no FastAPI imports except models) --
│   │   │                     #   matching/matching_reasoning (recommendation engine),
│   │   │                     #   scraping/cutover/chunking (staging→live pipeline),
│   │   │                     #   alumni/alumni_extraction/alumni_merge/pii (alumni intake),
│   │   │                     #   whitelist/excel_import/excel_removal/admin_actions (content lifecycle),
│   │   │                     #   otp/email (student result-unlock flow), and more
│   │   └── api/routes/       # routers, one module per resource (universities, alumni, widget,
│   │                         #   matching, student_submissions, pdfs, tasks, health)
│   ├── migrations/           # Alembic (async env, wired to app settings)
│   ├── scripts/              # one-off/manual-rerun CLI tools (e.g. backfill_chunk_program_tags.py,
│   │                         #   import_excel_universities.py) -- not wired into any route/task
│   └── tests/                # pytest; every endpoint gets a test in the same PR
└── frontend/
    ├── admin/                # Next.js admin panel (Tailwind v4 + Zod; strict TS)
    │   └── src/
    │       ├── app/          # pages: universities list + detail, alumni, leads, records
    │       ├── components/   # SiteHeader, DocumentsPanel, StudentProfileModal, icons
    │       └── lib/          # api client (Zod-validated), countries, upload/task-report helpers
    └── widget/                # Preact + Vite student widget (embeds into third-party host pages)
        ├── src/               # WidgetShell, ChatFlow, UploadFlow, PhoneCountrySelect,
        │                      #   MatchResults, ClassificationResult, and shared api/steps helpers
        ├── scripts/           # dev-time codegen (generate-phone-countries.mjs)
        └── e2e/               # Playwright specs (otp-unlock, phone-dropdown)
```

Conventions:
- Routers live in `app/api/routes/` and are included in `app/main.py`.
- Connection lifecycles are owned by `app/core/clients.py` (created/closed in the FastAPI lifespan, exposed on `app.state.clients`).
- Business logic goes in `app/services/`; routes stay thin.
- One-off/manual migration or backfill tools live in `backend/scripts/`, not `app/services/` — they're invoked directly (`python scripts/<name>.py`), not from a route or Celery task.
