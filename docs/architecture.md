# Architecture

Current, living reference for how this system fits together — the 4 real
components, how they connect, and the 3 real data pipelines that move
information through them. Where `docs/roadmap.md` describes *how a feature
came to be built* (chronological, includes deferred/reverted decisions),
this doc describes *what's actually running now*. If the two ever disagree,
this file and `docs/schema.sql` are authoritative.

---

## 1. The four components

| Component | What it is | Real path |
|---|---|---|
| Backend | FastAPI app | `backend/app/main.py` |
| Admin panel | Next.js app | `frontend/admin` |
| Student widget | Preact + Vite, embeddable script | `frontend/widget` |
| Celery worker | Same codebase/image as the backend, different entrypoint | `backend/app/worker.py` |

How they connect:

- **Backend** owns Postgres, Redis, and Pinecone (3 indexes — see §2)
  connections, built once in `app/core/clients.py` during FastAPI's
  `lifespan()` and exposed on `app.state.clients`. Routers: `health`,
  `admin_auth`, `admin_management`, `tasks`, `universities`, `pdfs`,
  `alumni`, `widget`, `matching`, `student_submissions`.
- **Admin panel never lets the browser call the backend directly.**
  `frontend/admin/src/app/api/backend/[...path]/route.ts` is a server-side
  catch-all proxy — it forwards method/query/body/content-type to the real
  backend (`NEXT_PUBLIC_API_URL`) and attaches the admin session header
  server-side, so the RBAC session token never reaches client-side JS. A
  few endpoints (submissions/records/leads/ai-responses) have their own
  dedicated proxy routes instead of the catch-all.
- **The widget calls the backend directly from the browser** —
  `frontend/widget/src/api.ts` fetches `/widget/submit-profile`,
  `/matching/search`, `/widget/submit-documents`,
  `/widget/submissions/{id}/request-report`, etc. straight from client code.
  This is why `ADMIN_CORS_ORIGINS` must include every real host page the
  widget is embedded on (see `docs/widget-embed-guide.md`) — the admin
  panel's own proxy setup means CORS is only ever a widget concern.
- **Celery worker** is the identical backend image, just started with
  `celery -A app.worker.celery_app worker` instead of `uvicorn`
  (`docker-compose.prod.yml`'s `celery-worker` service builds the same
  `./backend` context as `backend`). Broker and result backend are both
  Redis (`Celery("ai_recom", broker=redis_url, backend=redis_url)`). Each
  task (`scrape_university`, `cutover_university`, `send_match_report`)
  opens its own fresh async Postgres/Redis clients rather than reusing the
  FastAPI lifespan's, since those aren't available in a separate worker
  process. Runs `--pool=solo` (one task at a time, process-local Gemini
  rate pacing — see `llm_rate_limiter.py`).

---

## 2. The 3-tier matching flow

`backend/app/services/matching.py::_compute_path_and_candidates` runs these
tiers in order for every real `/matching/search` call:

1. **`alumni_precedent`** — hard-filters `alumni_profiles` (SQL join against
   `university_metadata`, `pinecone_status='synced'` only), then queries the
   `alumni` Pinecone index (top-3). A candidate counts only if its score
   clears `alumni_match_threshold` (default **0.75**, `app/core/config.py`).
2. **`approved_prior_suggestion`** (the 3rd tier, added per `roadmap.md`
   §9.15) — if alumni results come up short, tops up from the
   `approved_recommendations` table / `approved-recommendations` Pinecone
   index, same 0.75 threshold. Wrapped in try/except so a failure here falls
   through to the next tier rather than erroring the whole request.
3. **`university_fallback`** — queries the `university` Pinecone index
   (top-30, deduped to best-score-per-university, capped at 5 candidates)
   against `university_match_threshold` (default **0.85**). Deliberately
   fills in below-threshold candidates too if nothing clears the bar (real
   university scores cluster 0.81–0.84 in practice — a strict gate here
   made almost every result `no_match`, which was worse).
4. **`no_match`** — only when the university-fallback candidate pool itself
   is empty (zero universities pass the hard filter at all). Still runs
   `_find_near_miss_universities` to generate advisor-style guidance, never
   to fabricate a real match.

A single response can legitimately mix candidates from more than one tier
(each candidate's own `source` field says which).

**Candidate strength (`meets_threshold`).** Separate from whether a
candidate is *included* (similarity thresholds above), each one carries a
strength flag that only changes how confidently the AI words it and how the
widget draws the card (solid card vs. dashed "Other option to consider"); it
never changes the rank. Alumni/approved candidates: the student's CGPA must
be within 10 percentage points of the reference profile's and, when both
have the same test type, English within 0.5 IELTS / 5 PTE / 6 TOEFL
(`matching_closeness.py`). University candidates: similarity ≥ 0.85.
Budget is a hard-filter rule, not part of this check.

**Ranking** is the AI reasoning call's own judgement of fit (no scoring
formula); on AI failure candidates return in retrieval order with empty
reasoning and `reasoning_error` set.

**no_match / thin result.** `_find_near_miss_universities` keeps country and
visa as hard exclusions and relaxes CGPA/IELTS/PTE *and budget* into computed
gaps; the AI only phrases those numbers (`improvement_advice`, shown as the
widget's "Advisor note" on a no_match, and in the PDF report's "Worth Knowing
About" for a thin result).

**Categories vs. matching.** `evaluate_category_matrix` (§4, student matching
flow step 2) classifies the student for the widget and the stored submission;
`/matching/search` does not read its result. It filters on the raw profile
fields (e.g. `visa_rejection_history`, `preferred_countries`,
`budget_annual_gbp`). English-proof handling works the same way: a student
with no `english_test` who has `previous_education_fully_english` or
`moi_accepted` set is hard-filtered to universities whose `moi_allowed` is not
FALSE (NULL passes); a "conditional admission pathway" student gets no such
filter, since no university field records who runs one
(`_fixed_constraint_predicates`, kept in the near-miss pool too).

---

## 3. Staging→cutover lifecycle

University content never goes live directly. Every ingestion path (scrape,
PDF upload — see §4) writes chunks with `status='staging'`
only. An admin reviews staging content, then triggers **Cutover**
(`backend/app/services/cutover.py::run_cutover`):

1. `check_completeness()` — refuses if there are scrape errors, orphaned
   staging vectors, or an empty batch.
2. One Postgres transaction flips the currently-live `scraped` rows to
   `flagged` and the new `staging` rows to `scraped`, and auto-applies any
   non-conflicting `university_metadata_staging` field edits.
3. Pinecone is written and **fetch-confirmed before the Postgres
   transaction commits** — Postgres only commits once Pinecone is verified,
   not the other way around.
4. Retries up to 3 times; a failed attempt reverts the Pinecone side.

This is also where CLAUDE.md's non-negotiable delete rule ("Pinecone first,
then Postgres, on any delete") actually lives in code —
`backend/app/services/admin_actions.py::_delete_synced_vectors` deletes and
fetch-confirms the Pinecone vectors first and only deletes the Postgres row
if that succeeds; if Postgres deletion then fails, the row is marked
`pinecone_status='orphaned'` rather than the order ever being reversed.

**Restore (un-flag) never resurrects chunks** — a flagged row's own status
can flip back, but its actual content only goes live again via a fresh
scrape + a new cutover (stale-data protection). This is a deliberate,
final divergence from `docs/roadmap.md` §6 action 4's original plan — see
CLAUDE.md's non-negotiable rules.

---

## 4. Three real data pipelines

### University ingestion
Scrape (`app/services/scraping.py`, Firecrawl `/v1/scrape` for whitelisted
URLs) **or** PDF upload (`app/api/routes/pdfs.py` + `app/services/pdf_sources.py`
— only extracts and stores raw text at upload time, chunking is deferred
to this same scrape step) — both paths write `status='staging'` chunks. An
admin reviews via `app/api/routes/universities.py`/`tasks.py`, then Cutover
(§3) promotes staging → scraped and syncs Pinecone.

A one-time Excel bootstrap-import pipeline (Sprint 9, `app/services/
excel_import.py`) existed historically to seed ~275 universities from a
Data-team Excel rollup; it was removed (2026-10, see `docs/roadmap.md` §9.50)
once that one-off job was done. Universities it created still carry
`data_source='excel_import'` and their chunks `source_type='excel'` — the
admin's "Remove Excel data" action (`app/services/excel_removal.py`) remains,
as a separate, ongoing cleanup tool for that legacy content, independent of
the (now-removed) pipeline that created it.

### Alumni pipeline
1. Bulk upload — `app/api/routes/alumni.py::bulk_upload` →
   `app/services/alumni.py::bulk_upload`.
2. **PII redaction runs before any LLM sees the text** —
   `app/services/pii.py::redact_pii`, called immediately in `alumni.py`.
3. Extraction — `app/services/alumni_extraction.py::extract_profile`
   (structured LLM call over the redacted text).
4. Merge — `app/services/alumni_merge.py::merge_documents` reconciles
   multiple documents for the same alumnus (bundle/scalar/paired conflict
   handling).
5. Admin review/outcome (`alumni.py` review + outcome endpoints) → Pinecone
   sync sets `alumni_profiles.pinecone_status='synced'`.

Alumni Pinecone metadata holds only `alumni_id` — never GPA/IELTS/budget
fields on the vectors themselves (CLAUDE.md non-negotiable, enforced at
every write site above).

### Student matching flow
1. Widget posts the student's profile to `/widget/submit-profile`.
2. Stage 1, `app/services/widget.py::classify_profile` — pure
   classification into categories A/B/C/D (no I/O), a profile can land in
   more than one category at once.
3. Widget then calls `/matching/search` — Stage 2 runs the 3-tier flow (§2).
   `app/services/matching_ranking.py`'s single reasoning call produces BOTH
   a deep (full itemized breakdown) and shallow (short, honest summary)
   version of every candidate's justification plus the whole-response
   opening/closing text — `MatchResult` always carries both.
4. `app/api/routes/matching.py::search_matches` persists the full,
   un-redacted `MatchResult` to `student_submission_ai_responses`
   unconditionally, then returns `select_depth(result, "shallow")` to the
   widget — every real candidate shown, always, no hidden/locked ones
   (replacing the Sprint 8/9.x email-OTP unlock gate, removed 2026-10).
5. If the student wants the full depth, `POST /widget/submissions/{id}/
   request-report` saves their email and enqueues the `send_match_report`
   Celery task (`app/services/report_delivery.py`): it reads the already-
   persisted full `MatchResult` back, renders it as a PDF
   (`app/services/report_pdf.py`), creates a time-limited download token
   (`app/services/report_access.py`), and emails a link — never an
   attachment, since EmailJS's free tier (the only provider that currently
   delivers to real students) doesn't support them. `GET /widget/reports/
   {token}` serves the PDF, re-rendered fresh on every request.
6. The CRM's own backend can also invoke the matcher directly —
   `POST /crm/matches` (shared-secret gated, same `crm_router` as
   `/crm/submissions/*`) runs `search()` on a CRM-supplied profile and
   returns `select_depth(result, "deep")` immediately: no lock, no email
   gate, no PDF.

### Intake-based course catalog (in progress, branch `feature/intake-based-courses`)
Courses are a stable `course` row (university + name + degree + campus +
study mode) with one `course_intake` row per (month, year) or (term, year), e.g. "October 2027" or "Fall 2027"; the intake is the
unit of data and of refresh (`app/services/courses.py`,
`app/api/routes/courses.py`). Full design, decisions and phase plan:
`docs/adr-intake-based-courses.md`. Key facts:
- **It does not touch matching.** Matching reads only chunks +
  `university_metadata`; a course/intake reaches students solely through
  chunks, and only after a manual cutover. The course record being visible in
  admin therefore exposes nothing.
- **Per-intake replacement reuses the existing per-source machinery.** One
  `university_pdf_sources` row per intake (`course_intake.pushed_pdf_source_id`);
  a selective scrape (`run_scrape(pdf_ids=...)`) stages new chunks and cutover
  already retires live chunks only for sources that have fresh staging chunks.
  No chunk-level `intake_id` is needed.
- **Push** (`app/services/intake_push.py`): render the intake's PDF
  (`intake_pdf.py`) -> replace content under the SAME `pdf_id` (first time: new
  source) -> selective scrape of just that id with the metadata delta check
  skipped -> `staging` chunks. Live chunks keep serving until the manual cutover.
  Deactivating/deleting flags the source first (Pinecone-confirmed) and only then
  changes Postgres.
- **Discovery + extraction** (`sitemap_discovery.py`, `page_fetch.py`,
  `course_extraction.py`, `course_ingest.py`): sitemap -> filtered URL list -> AI
  classifies URLs by index -> light httpx fetch (no browser) -> AI extracts courses with
  per-field quotes -> deterministic guards (quote on page, numbers on page, no home-only
  fee, no wrong-year fee) -> catalog merge that never lets a null or a scrape overwrite a
  hand-edited field. A thin/blocked page is left blank and surfaced for a human to paste.
- **Refresh / ingest runs** (`course_discovery.py`, `refresh_engine.py`, Celery tasks
  `discover_university_courses`, `run_course_refresh`, `delete_old_data`, beat `resume_course_runs`):
  discovery persists `discovered_url` rows (new/changed/gone; admin accepts or ignores);
  an *ingest* run creates courses from accepted course pages, a *refresh* run re-reads the
  source pages of chosen intakes (scope = intake ids or one month+year). The unit is the
  PAGE; the checkpoint is the `refresh_run_item` table so a crash/pause resumes exactly. AI
  quota out -> run `paused` (auto-resume every 5 min by beat, or manual); thin/blocked page ->
  `needs_paste` (admin pastes text; same extract+guards path); gone/fetch/extract failure ->
  `skipped` (retry on demand). Intake PDFs are saved without enqueueing; the run enqueues ONE
  selective scrape of all pushed pdf ids at the end. Nothing cuts over automatically.
- **Automatic run and general pages:** one click starts discovery, then an auto run (courses,
  then the university's general pages: fees, scholarships, accommodation, admissions). Course
  facts that a page states once for everything (entry year, start month) are joined to each
  intake; a fee table keeps its amounts only when every amount is on the page; a pre-sessional
  English score is never taken as the course requirement; open days and fund totals
  ("3.3 million available") are not key dates or scholarships; a course whose name the AI words
  slightly differently on the same page keeps its row. Everything lands in `staging`; a person
  publishes.
- **Delete old data** (`old_data.py`, route `/universities/{id}/old-data`): removes everything
  that is not from the intake flow (old chunks and PDFs, whitelist links, legacy course entries,
  optionally the requirement columns) while the university and its intake data stay. Pinecone is
  cleared first, then Postgres. The admin must type the university name; this and Purge are the
  only hard deletes.
- The old Course Entries pages and CRM course import were removed. The table
  `university_pdf_course_entries` is still in the schema but nothing writes to it.

---

## See also

- `docs/schema.sql` — authoritative DB schema.
- `docs/roadmap.md` — chronological log of how features were built,
  including deferred/reverted decisions; §9 ("Design Gotchas Worth
  Remembering") is worth reading for *why*, not just *what*.
- `docs/local-dev.md` — how to run all of this locally.
- `DEPLOY.md` — how it's actually deployed in production.
