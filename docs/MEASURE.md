# Phase 0 Baseline Measurements

Measured 2026-12-06 on branch `refactor/phase0-measure` (from `origin/main` at 8fcf465).
Nothing in the code was changed. Machine: Windows 11 dev laptop, local Postgres/Redis in
Docker, **real Pinecone and Gemini**, fake student only (Test Student / test@example.com).
Numbers are from a laptop over home internet, so absolute search times will differ on the VPS.
Compare before/after on this same machine.

## 1. Build and test times

| What | Time | Notes |
|---|---|---|
| Backend Docker image, no cache | 3m 23s | image size 726 MB |
| Backend Docker image, cached | 3.6s | |
| Admin `next build` (Next 15.5.20) | 90.5s | measured in a clean worktree copy |
| Widget `vite build` | 1.2s (7.6s with npx start-up) | `widget.js` 164.7 kB, 47.5 kB gzip |
| Admin `tsc --noEmit` | 4.5s | one error from a stale dev-server `.next/types` file, not source |
| Backend test suite (`pytest`) | 4m 51s | 1470 passed, 70 deselected (smoke) |
| `ruff check` | 3s | 38 existing errors (see section 5) |

First load JS shared by all admin pages: 102 kB. Every page is statically prerendered
(`○`), i.e. a client-side shell with no server rendering.

## 2. POST /matching/search (in-process `search()`, per step)

Student: BSc Computer Science, CGPA 3.4/4.0, IELTS 6.5, wants MSc Data Science in the UK,
budget 20000 GBP. Steps are inclusive times, so nested steps overlap.

| Case | Total | Where the time went |
|---|---|---|
| Cold, first call of the process | 66.7s | embed 10.5s, approved-recs search 24.0s, university search 4.6s, chunk fetch 29.2s (2 calls, max 20.0s), fallback build 9.2s, ranking LLM 3.9s |
| Cold again (cache key deleted, embedding already cached) | 24.5s | approved-recs 4.0s, university search 4.0s, chunk fetch 9.1s, fallback build 9.1s, ranking 3.9s |
| Warm (pre-reasoning result cached in Redis) | 3.9s | all of it is the ranking LLM call (`rank_candidates`) |
| Thin / near-empty match (nothing fits, 2 fallback candidates) | 24.0s | embed 12.3s, university search 3.6s, chunk fetch 4.7s, ranking 3.4s |

Read-outs:
- The Postgres hard filters take 10-150 ms in every case. They are not the problem.
- The cost is network calls: Gemini embedding (10-12s when not cached), Pinecone queries
  (about 4s each), the chunk fetch (4.7-9.1s, and 20s once), and one LLM call (3.4-3.9s).
- The first call after process start is far slower than later cold calls (66.7s vs 24.5s).
- The thin case did not reach the no_match path (it fell back to 2 university candidates).
  A true no_match was not reproduced with this data.
- The HTTP endpoint adds the rate limiter (20 per 10 min per IP) and a background persist;
  neither was included here.

## 3. Slowest API endpoints (in-process, auth bypassed, median of 3, real DB)

DB holds 124 submissions, 245 university rows, 3117 action-log rows. Table row counts come
from `pg_stat_user_tables` estimates.

| Median | Endpoint | Rows | Size |
|---|---|---|---|
| 1137 ms | GET /health | - | 0.2 KB (pings Pinecone, so it is slow) |
| 1071 ms | GET /course-entries | 245 | 45 KB |
| 296 ms | GET /alumni/stored | 8 | 104 KB |
| 194 ms | GET /admin/leads/page (10) | 10 | 3.5 KB |
| 158 ms | GET /admin/leads (unpaginated) | 124 | 41 KB |
| 137 ms | GET /alumni/stored/page (4) | 4 | 54 KB |
| 107 ms | GET /admin/records/page (10) | 10 | 34 KB |
| 82 ms | GET /admin/activity/live | 0 | - |
| 60 ms | GET /universities/page (10) | 10 | 4.5 KB |
| 56 ms | GET /universities (unpaginated) | 245 | 101 KB |

Everything else is under 45 ms. Only GET list endpoints were timed. POST/PATCH endpoints
and the alumni/course-import Celery paths were not.

## 4. Admin pages (data loaded)

Browser load times were **not** measured: that needs a real admin login, which I will not
do with real credentials. Row counts below come from the endpoints each page uses.

| Page | Fetches | Rows per load |
|---|---|---|
| Leads | `/admin/leads/page` | 10-20, server-side |
| Records | `/admin/records/page` | 10, server-side |
| Alumni (stored) | `/alumni/stored/page` | 4, server-side |
| Universities | `/universities/page` | 10, server-side |
| User management | `/admin-management/users/page` | 10, server-side |

The unpaginated endpoints (`/admin/leads`, `/admin/records`, `/universities`,
`/alumni/stored`, `/admin-management/users`) still exist. `/admin/records` returns 211 KB
for 59 rows. Whether the front end still calls them needs a follow-up check before removal.

## 5. Candidates for removal (listed only, nothing deleted)

Tools: `ruff`, `vulture` (installed to a temp dir, not the venv), manual grep.
`deptry` and `knip` were blocked by the machine's Application Control policy (native
binaries); I did not work around it.

Backend:
- `app/services/crm_client.py:391` unreachable code after `return`.
- `app/services/ocr.py:52` unused import `PilImage` (vulture, 90%).
- Vulture's other 60% hits are route handlers and Pydantic validators (false positives).
- All 20 `pyproject.toml` runtime dependencies are imported somewhere in `app/` or `scripts/`.
- `ruff` reports 38 errors: 28 B008 (FastAPI `Depends` in defaults, usually intentional),
  6 E501, 2 I001, 1 B905, 1 UP017. `black --check` would reformat 6 files. `make lint`
  therefore fails today, which matters for the Phase 4 CI gate.

Frontend (manual cross-check, not `knip`):
- No unused packages. `react-dom`, `@types/*` and `typescript` have no direct import but are
  implicit requirements.
- `countries.ts` exists in both admin and widget (small duplication).

Files over about 500 lines (non-test), largest first:
`phoneCountries.ts` 1729 (generated data), `student_submission_admin.py` 1473,
`course_entry_import.py` 1368, `course-entries/import/page.tsx` 1069, `matching.py` 1017,
`alumni.py` 913, `matching_ranking.py` 879, `routes/universities.py` 854,
`student_submissions.py` 834, `universities/[id]/page.tsx` 786, `course_entries.py` 786,
`CourseEntryForm.tsx` 785, `scraping.py` 741, `alumni_intake.py` 699, `admin_actions.py` 626,
`cutover.py` 611, `course-entries/[universityId]/page.tsx` 571, `alumni/page.tsx` 549,
`routes/alumni.py` 527, `UploadFlow.tsx` 521, `report_pdf.py` 509, `admin/src/app/page.tsx` 504.
Largest tests: `test_alumni.py` 3674, `test_matching.py` 2448, `test_course_entry_import.py` 2069.

Untracked in the repo root, not mine: `backend/uvicorn.err`, `commits-own-project.txt`.

## 6. Differences from the master prompt

- Admin is on Next.js 15.5.20 (`^15.3.0`), not 16.
- Pagination is already done server-side for Leads, Records, Alumni, Universities and Users.
  Submissions has no `/page` endpoint yet.
- Phase 1 items already in main: shared Gemini client, parallel university fetch and
  cached query embedding (per your note). Warm vs cold above shows the remaining cost.
- `.github/workflows/deploy.yml` exists (SSH deploy on push to main) and is the failing
  workflow Phase 4 refers to. There is no CI test/lint workflow.
- Tests run against the dev DB's real content: the dev DB holds data pulled from
  production (see memory/roadmap), so no search result here should be quoted externally.
