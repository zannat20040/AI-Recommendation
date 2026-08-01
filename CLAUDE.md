# ShabujGlobal AI University Recommendation System

## Stack
- Backend: FastAPI (Python), PostgreSQL, Pinecone (3 indexes: university, alumni, approved-recommendations), Redis, Celery, MongoDB (logs only)
- Frontend: Next.js + Tailwind, admin panel and student widget are separate apps in the same repo
- See /docs/schema.sql for the full database schema — don't regenerate it, extend it.

## Non-negotiable rules
- On any delete: Pinecone first, then Postgres. Never the reverse. See docs/roadmap.md §9.2 ("Design Gotchas Worth Remembering").
- Status field values are only ever: staging | scraped | flagged. Don't invent new ones.
- Whitelist/PDF-link "remove" = flag, never a hard delete. Only the Purge action hard-deletes.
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

## Commands
- `make dev` — run all services locally
- `make test` — full test suite
- `make migrate` — run Alembic migrations