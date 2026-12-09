# ShabujGlobal AI University Recommendation System

## Stack
- Backend: FastAPI (Python), PostgreSQL, Pinecone (3 indexes: university, alumni, approved-recommendations), Redis, Celery
- Frontend: Next.js + Tailwind, admin panel and student widget are separate apps in the same repo
- See /docs/schema.sql for the full database schema — don't regenerate it, extend it.

## Non-negotiable rules
- On any delete: Pinecone first, then Postgres. Never the reverse. See docs/roadmap.md §9.2 ("Design Gotchas Worth Remembering").
- Status field values are only ever: staging | scraped | flagged. Don't invent new ones.
- Whitelist/PDF-link "remove" = flag, never a hard delete. Only the Purge action and the owner-requested "Delete old data" (a university's pre-intake data, type-the-name confirm) hard-delete.
- Alumni Pinecone metadata holds only `alumni_id`. Never add GPA/IELTS/budget fields to it.
- A student profile can match more than one category (A/B/C/D) at once — never route to just one and stop.
- Restore (un-flag) is source-level only and never resurrects chunks: restored content goes live
  only via a fresh scrape + cutover (stale-data protection). This intentionally diverges from
  docs/roadmap.md §6 Sprint 4 action 4 ("flip flagged→scraped directly") — final decision, 2026-07-16.

## Code conventions
- Python: type hints required, Pydantic for all request/response models, black + ruff.
- TypeScript: strict mode, no `any`, Zod for form validation.
- Folder structure: see /docs/folder-structure.md — don't restructure without discussion.
- Every new endpoint needs a test in the same PR, not a follow-up.

## Design system
- See /docs/design-tokens.md — use these tokens, don't invent new colors/fonts ad hoc.

## Git workflow (auto-commit policy)
- After completing any major task (a working feature, a bug fix, a migration, a passing test suite for a new endpoint), immediately run:
  1. `git add -A`
  2. `git commit -m "<type>: <short description>"` — use conventional commit prefixes (feat, fix, refactor, test, docs, chore)
  3. `git push`
- Do this at the end of each logical unit of work, not just at the end of the whole conversation. Don't batch multiple unrelated changes into one commit.
- Never commit if `make test` is failing — fix or flag first.
- Never force-push (`--force`) under any circumstance.
- If a commit touches /docs/schema.sql or docs/roadmap.md's §9 ("Design Gotchas Worth Remembering"), mention that explicitly in the commit message body.
- Skip auto-commit only for exploratory/throwaway scratch work explicitly marked as such by the user.

## Docs index
Read the relevant one before re-deriving something from code that's already documented.

- `docs/architecture.md` — current, living reference: the 4 real components and how they connect, the 3-tier matching flow, the staging→cutover lifecycle, and the 3 real data pipelines (university ingestion, alumni, student matching).
- `docs/local-dev.md` — how to run every service locally (backend, Celery worker, admin, widget) plus real gotchas hit doing it.
- `docs/SGE-AI-Counsellor-Project-Report.docx` — plain-English project report (Word) for all audiences, management to engineers: flow diagrams, architecture and stack, ER diagram, security facts, known gaps, and a costing section built from real provider prices (read 2026-10-19/20). Update its cost numbers when prices or models change.
- `docs/demo-presentation.md` — the spoken demo script (student → counsellor → admin → matching engine), verified against the code, plus a fact sheet of thresholds/limits and a list of claims the code does NOT support. Read before changing what the demo says.
- `docs/roadmap.md` — chronological log of how features were actually built, including deferred/reverted decisions and root-caused bugs; §9 ("Design Gotchas Worth Remembering") is worth reading for *why*, not just *what*. Historical record — where it conflicts with `docs/architecture.md` or `docs/schema.sql`, those two win.
- `docs/schema.sql` — authoritative DB schema. Don't regenerate it, extend it.
- `docs/folder-structure.md` — repo layout reference. Don't restructure without discussion.
- `docs/alumni-ui.md` — alumni admin page structure, the real `review_status` values, the field-source/conflict-tag pattern, and the responsive-table gotcha (flex-item `min-width: auto`).
- `docs/design-tokens.md` — design system tokens (current dark "Indigo Nightshift" palette). Use these, don't invent new colors/fonts ad hoc.
- `DEPLOY.md` — production deployment (Dokploy, `docker-compose.prod.yml`, nginx). Dev-mode setup lives in `docs/local-dev.md` instead.
- `docs/widget-embed-guide.md` — how to embed the student widget on a host page, including its full-viewport takeover behavior.
- `docs/crm-integration.md` — CRM/admin API integration surface, including which endpoints use the shared secret vs. real per-user admin sessions.
- `.env.prod.example` — production environment variable reference.

## Commands
- `make dev` — Postgres/Redis containers + backend only. Does **not** start the Celery worker or either frontend — see `docs/local-dev.md` for the full local stack.
- `make test` — full test suite
- `make migrate` — run Alembic migrations