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

## Phase 1, slice 1: reuse the Pinecone index handle (branch perf/search-dedupe-pinecone)

Cause measured first: building `Pinecone()` + `Index()` per query cost 2-45 s for `Index()`
(it looks up the index host over the network) plus about 2.3 s for the query on a fresh
connection; a reused handle answers in about 0.4 s. One cold search makes about 22 queries.

Change: `_get_index` in `matching_retrieval.py` caches one handle per index. Also,
`_fetch_chunks_concurrently` returns early for an empty list instead of warming embeddings.

| Case (same fake student) | Before | After |
|---|---|---|
| Cold, first call of the process | 66.7 s | 63.7 s |
| Warm (cached) | 3.9 s | 4.3 s |
| Cold again | 24.5 s | 10.8 s |
| Thin match | 24.0 s | 19.6 s |

Same 5 universities in every cold run; the order changes between runs because the ranking
LLM reorders them. The "before" run did not print the university ids, so identical results
are supported by the unchanged 1470 passing tests, not by a direct before/after diff.
The first call is still slow: each index handle is built once per process (2-45 s each) and
the topic embeddings are computed once. Warming both at startup is the next slice.

## Phase 1, slice 2: warm up at server start (branch perf/search-startup-warmup, stacked on slice 1)

`warm_matching` (matching_retrieval.py) builds the three Pinecone index handles and the
topic embeddings in the background when the app starts. It never raises, and it is turned
off in tests with `MATCHING_WARMUP_ENABLED=false` (setting `matching_warmup_enabled`).

| First search after a server start (same fake student) | Time |
|---|---|
| Before slice 1 | 66.7 s |
| After slice 1 | 63.7 s |
| After slice 2 (warm-up finished in the background in 19.7 s) | 34.4-37.8 s |

What the remaining 34 s is made of (per step, after warm-up):
- student query embedding (Gemini): 10.7 s, one call, cannot be pre-warmed
- alumni, approved and university Pinecone queries: 1.9 + 2.1 + 1.8 s, run one after another
- per-university chunk lookups: 5 main + 10 topic queries, 8.6 s wall time
- ranking LLM call: 4.5 s

Next candidates: run the three independent Pinecone tier queries together, and find out why
one Gemini embedding call takes about 10 s.

## Phase 1, slice 3: build the Gemini embedder once (branch perf/search-embed-latency, stacked on slice 2)

Cause measured first: a raw Gemini embed call takes 0.4-0.7 s, but `get_embedder()` took
14-17 s per call because the project has 12 API keys and it builds one `genai.Client` per
key every time. An embed with an already-built embedder takes 0.5 s. No 429/retry sleeps were
involved.

Change: `get_shared_embedder` (gemini_embed.py) builds it once per process; only the matching
search path uses it. Celery tasks keep `get_embedder`, because the client is tied to the event
loop it first ran on and each Celery task uses a new loop.

| Same fake student, fresh server | Before slice 3 | After slice 3 |
|---|---|---|
| First search after start (warm-up done) | 34.4-37.8 s | 22.6 s |
| Warm (cached) | 4.3 s | 3.5 s |
| Cold, new embedding | about 24 s (slice 1) | 11.1 s |

Same 5 university ids in every run before and after. The remaining ~11 s of a cold search
is Pinecone queries (three tiers one after another, then 5 + 10 chunk queries) and the
ranking LLM call.

## Phase 1, slice 4: start the approved and university queries together (branch perf/search-tier-parallel, stacked on slice 3)

Measured first (warm process, cold search): the alumni, approved and university Pinecone
queries ran one after another, 1.3-2.1 s each.

A first attempt started all three before the alumni result was known. It made 5 existing
tests fail, because those tests (rightly) require the approved and university tiers to be
untouched when alumni already fill the slots. It was dropped, and no test was changed.

Final change: once zero alumni candidates are confirmed (the approved tier is always tried
next), `_start_tier_prefetch` starts the approved and university queries together. A started
query is reused only when the real call asks with the exact same inputs; otherwise it is
dropped and the call is made as before. So results are identical by construction. The
helper never raises. Cost: when approved finds candidates, the early university query is
wasted (one extra Pinecone query), and the two hard-filter SQL calls run twice (about 10-50 ms).

| Cold search, warm process, same fake student | 5 runs | Median | Best |
|---|---|---|---|
| Before slice 4 | 20.2, 18.8, 11.8, 13.5, 11.0 s | 13.5 s | 11.0 s |
| After slice 4 | 20.2, 11.3, 8.0, 8.9, 8.4 s | 8.9 s | 8.0 s |

Run-to-run noise is large (network), the first run in a process is always the slowest. The
queries really overlap: both start at the same time offset (1.3 s and 1.3 s). Same 5
university ids in every run. Not helped by this slice: a student who has alumni matches
(the queries are in sequence there by design), the first search after a start (22.6 s,
unchanged), and the cached search (3.6 s, which is the ranking LLM call).

## Phase 1, slice 5: build the ranking LLM client at start-up (branch perf/search-warm-llm, stacked on slice 4)

Measured first: in a fresh process the first search spent 11.9 s building the shared LLM
client (`get_shared_structured_llm`, one `genai.Client` per key). That build is synchronous,
so it also froze the server's event loop for those 12 s (other requests stalled).

Change: `warm_matching` now builds it in a worker thread at start-up, together with the
Pinecone handles and topic embeddings. Warm-up takes about 26 s in the background.

| Same fake student, fresh server | Before slice 5 | After slice 5 |
|---|---|---|
| First search after start (warm-up done) | 22.6 s | 14.3 s |
| Cold repeat | about 9-13 s | 10.2 s, 12.0 s |

Same 5 university ids; the ranking call works on the client built in the other thread
(opening message present). A request that arrives during the first 26 s still pays whatever
part of the warm-up has not finished yet.

## Phase 1, step 3: deadline on POST /matching/search (branch perf/search-deadline, stacked on slice 5)

Decided with the owner: 60 seconds, then HTTP 504 with `{"detail": "The search took too long.
Please try again."}`. The widget already retries once and shows a "Try again" button for any
failed search, so it needs no change. Setting: `matching_search_timeout_seconds` (60.0). A
timed-out search saves nothing for the submission. Not applied to the CRM route
`/crm/matches` (server-to-server, not asked for).

Live check against real services with the deadline set to 3 s, request sent right after
start-up: 504 after 3.2 s; with 60 s the same search returned 200 with 5 candidates.

Two problems found by that check, both fixed in the same change:

1. A deadline cannot fire while the event loop is blocked. A request that arrived during the
   start-up warm-up built a second Gemini embedder directly on the event loop (14-17 s
   freeze), and the 3 s deadline fired after 17.0 s. Before the fix, a hostname lookup during
   warm-up took 14.5 s versus 0.01 s without it, which could also have caused Redis
   connection timeouts for the first requests after a deploy.
2. Fix: the shared embedder and shared LLM client are now built only in worker threads
   (`asyncio.to_thread`, in the warm-up and on the search path), under a lock so concurrent
   callers wait for one build instead of making two.

| After the fix | |
|---|---|
| 3 s deadline, request during warm-up | 504 after 3.2 s |
| Worst event-loop stall during warm-up and a search | 126 ms (was about 14 s) |
| Warm-up duration | 12 s |

Still true: a search that arrives in the first ~30 s after a start waits for the rest of the
warm-up (one measured at 37.5 s, still under the 60 s deadline).

## Phase 1, step 5: cache review (no code changed)

| Cache | Where | Limit / expiry | Student data |
|---|---|---|---|
| Search candidates (`search_cache.py`) | Redis | 24 h, cleared on university, alumni and approval changes | Value: universities and grounding text only. Key: a hash of the profile without name, email, phone |
| Query embeddings (`_embed_query_cache`) | process memory | 256 entries | Academic profile text, no name, email or phone; never written to disk |
| Topic embeddings, Pinecone handles, Gemini clients | process memory | fixed small set | none |

Finding: the search cache almost never helps a different student. The key includes
`submission_id` (new for every widget submission) and `priority`; matching reads neither.
Checked with the real key function: same profile with two submission ids gives two keys, and
priority high/low gives two keys. So a hit happens only when the same submission is searched
again (the widget's retry). Each of those one-off entries is also added to the index set of
every qualifying university (from the code; Redis memory use not measured).

Not changed, waiting for the owner: excluding the two fields would let students with an
identical profile share a candidate list for up to 24 h. The ranking text is still generated
fresh each time. The known gap in `search_cache.py` would then matter more: a university that
newly becomes eligible does not clear older entries, so they can miss it until they expire.

## Phase 1 summary (same fake student, same laptop)

| Case | Baseline | Now |
|---|---|---|
| First search after a server start (warm-up done) | 66.7 s | 14.3 s |
| Cold search, warm server | 24.5 s | about 9-12 s |
| Cached search | 3.9 s | about 3.6 s |
| Thin match | 24.0 s | 19.6 s (last measured after slice 1) |

Branches are stacked and must be merged in this order: `perf/search-dedupe-pinecone`,
`perf/search-startup-warmup`, `perf/search-embed-latency`, `perf/search-tier-parallel`,
`perf/search-warm-llm`, `perf/search-deadline`. Nothing is on `main`, so nothing is deployed.

## Phase 1, step 5: cache fix applied (branch perf/search-cache-key, stacked on perf/search-deadline)

The owner chose to share entries. `search_cache.FIELDS_NOT_IN_KEY` now leaves out name,
email, phone, `submission_id` and `priority`. A guard test fails if matching code starts
reading one of them.

Live check, four fake students with the same profile and different submission ids:
student 1 took 13.7 s (search 5.5 s, ranking LLM 8.2 s); students 2-4 took 4.5, 3.7 and
4.1 s (ranking LLM only). The cached value holds no contact details or submission id and is
about 73 KB per profile. The LLM call alone varies widely (3.7-8.2 s), so one cache hit can
still be slow.

Merge order is the one listed above with `perf/search-cache-key` added last.

## Phase 2, slice 1: sidebar badges (branch admin/phase2-leads)

Checked first: the Leads page already pages (20 rows), searches, filters, counts tabs and
sorts on the server, so it was not changed. The "Submissions" page in the plan no longer
exists in the admin (removed 2026-08-01; Leads covers its documents).

Found: on every page change the sidebar downloaded seven full lists only to count them.
Replaced by `GET /admin/sidebar-counts` (one SQL query, same per-page read permissions).

| What the sidebar loads on each page change (real dev data, in-process) | Before | After |
|---|---|---|
| Requests | 7 | 1 |
| Data | 402.2 KB | 0.1 KB |
| Time (median of 5) | 1518 ms | 44 ms |

A test checks each number against the length of the list it replaced. Not checked in a real
browser (needs an admin login).

Now unused by the admin, kept for the Phase 3 removal list: `listRecords` and `listLeads` in
`lib/api/records.ts`, and the proxy routes `app/api/records/route.ts` and
`app/api/leads/route.ts`. The backend endpoints behind them were not checked for other users.

## Phase 2, slice 2: 20 rows per page (branch admin/phase2-page-size)

Owner's decision. Records, Universities and Users went from 10 to 20; Leads already used 20.
Alumni stored batches stay at 4: its cards are large (4 batches were 54 KB in Phase 0), so 20
would have meant roughly 270 KB per page. Both numbers now live in one place,
`frontend/admin/src/lib/pagination.ts` (Records and Alumni had defined theirs twice), and the
backend defaults of the `/page` endpoints match. Two tests that asserted the old default of 10
were updated.

Not changed: the course-entry list and the PDF list inside a university (10 per page). They
page and filter in the browser, so they are a separate server-side pagination task.

## Phase 2, slice 3: same look on every admin page (branch admin/phase2-consistency)

Owner approved all six fixes, with one page width everywhere.

| Item | Before | Now |
|---|---|---|
| Page-number bar | three copies in two designs | one, `components/PaginationBar.tsx` (the Universities design, with "...") |
| Loading | plain "Loading..." text on four pages | placeholder rows (`SkeletonList`) |
| Page error box | two styles | one, `components/ErrorBox.tsx` |
| Empty list message | plain text on several pages | one, `components/EmptyBlock.tsx` |
| Page title | four sizes | one, `PAGE_TITLE` in `lib/ui.ts` |
| Page width | 896 to 1280 px | 1280 px, `PAGE_CONTAINER` in `lib/ui.ts`, skeletons too |

Not changed: login and password pages, and the notices with icons that appear after an action.
This is a looks change only, so there are no timing numbers. Not checked in a real browser
(needs an admin login).

## Phase 2, slice 4: course list paged and searched by the server (branch admin/phase2-server-lists)

Measured first on dev data: the biggest university has 2306 courses and the page downloaded all
of them to show 10. New: `GET /universities/{id}/course-entries/page` (20 rows, server search)
and `GET /universities/{id}/course-entries/{entry_id}` (for the Edit link).

| Biggest university (service call, median of 5) | Before | After |
|---|---|---|
| Data sent | 4651 KB | 51 KB |
| Time | 270 ms | 16 ms |

Six searches on those rows gave the same ids in the same order as the old browser filter.
"Select all" still covers every match, because the page response lists all matching ids.

Not changed: the PDF list inside a university. The most PDFs on one university is 3 (0.6 KB),
and "Get latest data" needs the whole list.

Now unused by the admin, for the Phase 3 removal list: `listCourseEntries` in
`lib/api/courseEntries.ts` (the backend list endpoint behind it was not checked for other users).
Not checked in a real browser (needs an admin login).

## Phase 4, slice 1: checks before deploy (branch chore/phase4-ci)

`.github/workflows/ci.yml` runs black, ruff, migrations on an empty database, the tests and
both frontend builds on every branch; `deploy.yml` now waits for it. The 38 lint errors are
fixed. The first runs on GitHub showed 11 tests that only passed with a developer's own `.env`
and database; the tests were fixed, not the app.

## Phase 5, slice 1: one Gemini limit shared through Redis (branch perf/phase5-shared-gemini-limit)

The 14 calls a minute per key were counted separately in each process. With
`gemini_shared_rate_limit` (default on) the API and Celery count them together in Redis. If
Redis is down, each process paces itself as before. The key itself is never stored, only a hash.

Effect to know before merging: a running scrape and a student's search now use the same budget.
With 12 keys that is 168 calls a minute; with only one key a search could wait behind a scrape.
The number of keys on the server has not been checked.

## Load test of POST /matching/search (2026-12-08)

Fake students, real Postgres and Redis, Gemini and Pinecone replaced by fakes with fixed delays
(Pinecone 0.4s a query, embedding 1s, reasoning 6s). One laptop, 8 CPUs, Windows. Tool:
`backend/scripts/load_test_search.py` (how to run it is in its first lines).

Searches sent at the same moment; one web process:

| Students | Before | After |
|---|---|---|
| 20 | median 19.1s | median 11.7s |
| 100 | all 100 timed out (504) | all answered, median 15.3s |
| 300 | all timed out | all answered, median 28.2s |
| 1000 | all timed out | 379 answered, 516 timed out, 105 could not connect |

Cause: a search makes 18 Pinecone queries, and they waited in the default thread pool
(12 threads here, fewer on a smaller server). They now have their own 64 threads.

More web processes, 300 students at once: 1 worker 42.8s, 2 workers 26.4s, 4 workers 19.9s.
With 1000 at once and 2 or 4 workers the test itself failed on this laptop, so there is no number.
To try on the server, set `WEB_CONCURRENCY=2` in its `.env` (uvicorn reads it), measure, then 3.
Each worker can open 15 database connections and Postgres allows 100 in total.

Not covered by this test: Gemini's limit. With 12 keys of separate projects it is about 168
reasoning calls a minute, which is lower than what the web server can now do.
