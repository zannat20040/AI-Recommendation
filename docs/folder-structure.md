# Folder Structure

Referenced from CLAUDE.md. Don't restructure without discussion.

```
/
├── CLAUDE.md
├── DEPLOY.md                 # production deploy (Dokploy, docker-compose.prod.yml, nginx)
├── Makefile                  # dev / test / migrate / lint targets (local only, see docs/local-dev.md)
├── docker-compose.yml        # local Postgres + Redis
├── docker-compose.prod.yml   # production stack: postgres/redis/backend/celery-worker/
│                              #   admin-frontend/nginx
├── nginx.conf                # production reverse proxy config (real Dokploy sslip.io hostnames)
├── nginx/Dockerfile          # multi-stage build: bakes frontend/widget's built dist/ into the nginx image
├── .env.prod / .env.prod.example   # production env vars (see DEPLOY.md)
├── .claude/                  # Claude Code project config (skills, settings)
├── docs/                     # schema.sql, roadmap.md (§9 has the "gotchas" list), design-tokens.md,
│                              #   architecture.md, local-dev.md, widget-embed-guide.md, crm-integration.md, this file
├── backend/                  # FastAPI app
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── .env.example          # copy to backend/.env
│   ├── app/
│   │   ├── main.py           # FastAPI app factory + lifespan
│   │   ├── worker.py         # Celery app + task entrypoints (thin wrappers over services)
│   │   ├── core/             # config (pydantic-settings), shared clients (PG/Redis/Pinecone),
│   │   │                     #   auth.py (CRM shared-secret gate), admin_auth.py (per-user RBAC:
│   │   │                     #   sessions + require_permission)
│   │   ├── services/         # business logic (no FastAPI imports except models) --
│   │   │                     #   matching/matching_reasoning (recommendation engine),
│   │   │                     #   approved_corpus (3rd matching tier's corpus, see docs/architecture.md),
│   │   │                     #   scraping/cutover/chunking (staging→live pipeline),
│   │   │                     #   alumni/alumni_extraction/alumni_merge/pii (alumni intake),
│   │   │                     #   whitelist/excel_removal/admin_actions (content lifecycle),
│   │   │                     #   report_pdf/report_access/report_delivery/email (full-report-by-email flow),
│   │   │                     #   courses (intake-based course catalog, see docs/adr-intake-based-courses.md),
│   │   │                     #   intake_pdf/intake_push (per-intake PDF + push to the scrape pipeline),
│   │   │                     #   page_fetch/sitemap_discovery/course_extraction/course_ingest (new course discovery + extraction),
│   │   │                     #   course_discovery/refresh_engine (discovered-URL diff, durable refresh/ingest runs; routes/course_refresh.py),
│   │   │                     #   gemini_embed (text embedding via Gemini, replaced Pinecone's hosted
│   │   │                     #   inference 2026-10 -- see roadmap §9.51), and more
│   │   └── api/routes/       # routers, one module per resource (universities, alumni, widget,
│   │                         #   matching, student_submissions, pdfs, tasks, health, admin_auth,
│   │                         #   admin_management, sidebar)
│   ├── migrations/           # Alembic (async env, wired to app settings)
│   ├── scripts/              # one-off/manual-rerun CLI tools (e.g. backfill_chunk_program_tags.py,
│   │                         #   create_admin_user.py) -- not wired into any route/task
│   └── tests/                # pytest; every endpoint gets a test in the same PR
└── frontend/
    ├── admin/                # Next.js admin panel (Tailwind v4 + Zod; strict TS)
    │   └── src/
    │       ├── app/          # pages: universities list + detail, alumni, leads, records,
    │       │                 #   login (RBAC), settings/user-management (staff accounts),
    │       │                 #   settings/access-control (role/permission management)
    │       ├── components/   # SiteHeader, DocumentsPanel, StudentProfileModal, icons,
    │       │                 #   RouteGuard (per-permission page gate), AccessDenied,
    │       │                 #   PaginationBar, ErrorBox, EmptyBlock (shared by admin pages)
    │       └── lib/          # api client (Zod-validated), countries, upload/task-report helpers, ui.ts (page width, title),
    │                         #   admin-session.ts, permissions-context.tsx, route-permissions.ts (RBAC)
    └── widget/                # Preact + Vite student widget (embeds into third-party host pages;
        │                      #   full-viewport takeover layout, not a small corner bubble)
        ├── src/               # WidgetShell, ChatFlow, UploadFlow, PhoneCountrySelect,
        │                      #   MatchResults, ClassificationResult, and shared api/steps helpers
        ├── scripts/           # dev-time codegen (generate-phone-countries.mjs)
        └── e2e/               # Playwright specs (phone-dropdown)
```

Conventions:
- Routers live in `app/api/routes/` and are included in `app/main.py`.
- Connection lifecycles are owned by `app/core/clients.py` (created/closed in the FastAPI lifespan, exposed on `app.state.clients`).
- Business logic goes in `app/services/`; routes stay thin.
- One-off/manual migration or backfill tools live in `backend/scripts/`, not `app/services/` — they're invoked directly (`python scripts/<name>.py`), not from a route or Celery task.

- `frontend/admin/src/components/courses/` and `src/app/universities/[id]/courses/` — intake-based course catalog UI (see docs/adr-intake-based-courses.md). `Pager.tsx` is the shared 5-per-page pager.

- `backend/app/services/requirements_rollup.py` -- rolls per-intake course data up into university-level requirement proposals (see roadmap 11.z).
- `backend/app/services/old_data.py` -- "Delete old data": removes a university's pre-intake data, keeps the university and its intake data (see roadmap 11.al).
