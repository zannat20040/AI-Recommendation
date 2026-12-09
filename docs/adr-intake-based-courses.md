# ADR: Intake-based course data model + automated course discovery/refresh

Status: **Accepted. Phases 0-2, 4a and 4b/5 (backend complete) done; implementation continuing phase by phase** — 2026-12-05
Branch: `feature/intake-based-courses` (never merged to `main` until the owner says so)

## Context

Course data is currently one JSONB blob per course (`university_pdf_course_entries.fields`).
Intakes are a flat `intakes: list[str]` inside that blob, so fees/deadlines/requirements cannot
differ per intake, and a refresh of one intake cannot be isolated from the rest. Courses arrive from
a CRM import, and updating them means hunting down links/PDFs by name.

Goal: course = stable entity, **intake = unit of data and of refresh**. Courses are created by AI
from the university's own pages (sitemap → page → extraction), not imported from the CRM.

## Decisions (all confirmed by the owner)

1. **Identity.** `course` = (university, normalized name, degree level, campus, study mode).
   `course_intake` = (course, intake month, intake year). Real data justifies campus + study mode in the
   key (Strathclyde: 9 same-name courses with different fees under one university).
2. **Intake data is narrative-first.** Matching keeps using *university-level* minimums
   (`university_metadata`), unchanged. Course/intake data is for display, PDF and RAG only, so
   fields are consolidated paragraphs: one `english_requirement` (all tests, component minimums, MOI),
   one `fees` paragraph (+ optional headline tuition number), academic, country-specific, scholarships
   list, accommodation, dates, enrolment. Absent on the page => `null`, never invented.
3. **No auto-cutover.** Cutover stays a manual admin action ("Go live").
4. **No separate approve step.** AI-created courses/intakes exist immediately as normal admin records
   (badge: AI-created, needs review). Their data becomes PDF -> scrape -> `staging` chunks and waits
   there. Nothing reaches students until manual cutover. Verified: `matching*.py` never reads
   course-entry tables, so the record being "live" in admin does not expose it to students.
5. **Firecrawl is dropped for the NEW feature only.** Existing whitelist scrape/discovery stay on
   Firecrawl; a `PageFetcher` interface keeps a later whole-system switch cheap.
6. **No headless browser.** Fetch = `httpx` + `trafilatura`. Thin/empty content => item state
   `needs_paste`, a per-URL paste box in admin; AI extracts from the pasted text and the normal flow
   continues. A paste is stale by definition: a later refresh retries the fetch first and never silently
   reuses an old paste.
7. **Rollout.** Migrations are written and verified (up/down/up) ONLY against a blank local DB. No
   migration against the real DB. One university at a time; its old garbage data is cleared first by an
   explicit "Reset university" admin action (Pinecone first, then Postgres, type-the-name confirm) and
   re-entered from scratch. Consequence: no backfill phase, no legacy-chunk coexistence problem.
8. The whitelist stays: it is the only source of university-level metadata (the delta check in
   `run_scrape`) and of general (non-course) chunks. Discovery proposes general pages (fees,
   accommodation, admissions) as whitelist *candidates* in the same pass.

## Phase 0 findings (code verified, no behavior changed)

| Question | Finding | Consequence |
|---|---|---|
| Can a scrape target specific sources? | Yes. `run_scrape(url_ids, pdf_ids)` is selective; supersede is per `pdf_id` / `source_url` (`scraping.py` `_SUPERSEDE_STAGING_FOR_*`). | Reuse as is. |
| Does cutover replace per source? | Yes. `_SELECT_FLIP_SETS_FOR_UPDATE` retires live chunks only for sources that have fresh staging chunks (`cutover.py`). | **A chunk-level `intake_id` column is NOT needed.** One `university_pdf_sources` row per intake (`course_intake.pushed_pdf_source_id`) already gives "replace exactly this intake's chunks". Supersedes the earlier idea of stamping `intake_id` on `university_chunks`. |
| Per-intake cutover? | Cutover promotes ALL non-superseded staging chunks of the university. | With one-university-at-a-time and manual cutover this is fine: "Go live" is per university. Per-intake cutover would need a `pdf_ids` scope parameter — deferred, not required. |
| Does a selective PDF scrape touch university metadata? | `run_scrape` always runs the delta check over the scraped content, even for a lone PDF. | Course/intake PDFs would feed course-level numbers into the university-level metadata delta. Intake mode needs a `skip_delta_check` flag. **Must do before any intake push.** |
| Does matching read course entries? | No (`matching*.py` has no reference). | The staging-gate in decision 4 holds. |
| Dev/prod separation | `Settings.environment` + separate Pinecone keys exist. | Confirm the dev Pinecone project is separate before the first push. |

Link sources: a URL that is specific to one intake is scraped as its own source (per-source replace
already works). A page shared by several intakes/courses is course-level content: its raw chunks are
untouched by a single-intake refresh; the intake-specific content lives in that intake's PDF.

## Target data model (sketch, not final DDL)

- `course` — university, name, degree_level, campus, study_mode, duration, unique key above.
- `course_intake` — course_id, intake_month, intake_year, `status` (`active|inactive`, NOT the chunk
  vocabulary `staging|scraped|flagged`), `data` JSONB (narrative fields), `staged_data`, per-field
  provenance (`scrape|manual|paste`, locked flag), `pushed_pdf_source_id`, `pushed_at`, last refresh
  state. Reactivating an inactive intake requires a fresh scrape (same stale-data rule as Restore).
- `course_source` — course_id/intake_id, url, role (course_page|fees|scholarship|accommodation|…),
  `content_hash`, `first_seen`, `last_seen`, `state` (`ok|thin|pasted|gone`), pasted text + date.
- `course_intake_history` — per-change diff, for audit.
- `refresh_run` / `refresh_run_item` — durable checkpoint per university run; item = one intake.
  Transient error => bounded retry then skip; permanent per-item error => skip with reason;
  quota/credit exhaustion => whole run `paused`, auto-resume by probe, notify once on pause and once
  on resume. Manual Retry for skipped items only. Reuses `scrape_lock` and `llm_rate_limiter`.
- Course discovery (sitemap) extra tables only as needed: url set + hash for new/changed/gone diffs.

## Flow

1. **Discover:** `robots.txt` -> sitemap(s) -> code pre-filter (same domain, path keywords, dedupe,
   cap) -> AI classifies the URL list only (course detail / listing / fees / scholarship /
   accommodation / general). Every returned URL is verified to exist in the sitemap (no hallucinated
   URLs). No sitemap => admin gives a listing URL, bounded same-domain crawl.
2. **Fetch:** httpx + trafilatura; thin-content check is code, not AI (length, must-have keywords).
3. **Extract:** AI returns 0..N courses per page, each with intakes and per-field *source quotes*.
   Code verifies each quote occurs in the page text and every number in a generated paragraph occurs
   in its quote; otherwise the field is blank + flagged. Listing pages yield names/links only.
   One fee with no intake label => applied to all intakes of that course (provenance `inherited`);
   a page naming a different academic year than the intake => flagged, not applied.
   International vs home fee must be distinguished; if only home/UK fee is shown => `null` + flag.
4. **Match/create:** exact normalized key => update; fuzzy => ask admin; none => create (AI-created badge).
5. **Persist:** intake data saved, PDF generated in memory, pushed as that intake's own
   `university_pdf_sources` row via the existing push (re-push supersedes the old source), selective
   scrape (`pdf_ids`, no delta check) => `staging` chunks. Stop. Admin reviews, then manual cutover.
6. **Re-run:** sitemap diff (new URL / changed hash / gone URL), only changed pages re-extracted.
   Gone/unseen courses are flagged for the admin, never auto-inactivated or deleted.

## Non-negotiables kept

Pinecone-first deletes; chunk status vocabulary unchanged; "remove" = flag, only Purge hard-deletes;
alumni metadata untouched; admin UI stays light (background runs, paginated lists, summary-only list
rows, small polled status endpoint); every new endpoint ships with a test.

## Removal list (last phase, after the new flow is proven)

`crm_client.py`, `course_entry_import.py`, `course_import_lock.py`, their routes and admin UI,
`course_import_university_mapping`, `crm_course_id`/`crm_university_id`/`pending_removal`/`source='crm'`.
Kept: `POST /crm/matches` and the CRM shared-secret admin API (different feature).
Also retire the manual `university_metadata.available_intakes/available_degrees` (computed from
courses/intakes) and `course_pdf_status/course_pdf_downloaded` (replaced by per-intake completeness).

## Phases

0. This ADR + branch (done).  1. Blank-DB migration (up/down/up) -- done.  2. `skip_delta_check` +
per-intake push -- done (replace content under the SAME pdf_id, never flag-then-create: flagging cascades to LIVE
chunks immediately and would blank the data before cutover).  3. Admin UI: course/intake pages, narrative form, status toggle, needs-paste tab.
4. `PageFetcher` + discovery + extractor + guards (test on Bloomsbury Institute London first, then
Nottingham Trent London).  5. Refresh-run engine.  6. Reset-university action.  7. CRM removal.

Phase 4a = fetcher, sitemap discovery, extractor + guards, catalog ingest (services only) -- done.
Phase 4b/5 -- done: `course_discovery.py` (discovered_url diff new/changed/gone, accept/ignore, Celery task +
Redis status, no inline 504), `refresh_engine.py` (durable runs, item = PAGE url; quota -> `paused` + auto-resume
beat every 30 min + manual resume; thin/blocked -> `needs_paste`; gone/fetch/extract failure -> `skipped`,
"retry skipped"; cancel; per-university `refresh` lock; per-run ONE selective scrape of all pushed pdf ids;
per-item paste endpoint, pasted text used once and never stored), routes `/universities/{id}/course-sources/*`.
A scoped refresh (`only_intake_ids`) touches only the chosen intakes and never creates courses/intakes.
Unchanged page (content hash) -> no AI call. Phase 3 (admin UI) built 2026-12-05, type-checked but NOT yet browser-verified. Remaining: 6 Reset-university, 7 CRM removal.
Build order change: UI (3) follows the backend phases 4-5 it visualises; see roadmap section 11.


## Addendum 2026-12-05: requirements rollup

University-level minimums are proposed from the intakes by `requirements_rollup.py` (lowest non-zero number, any-True boolean) into the Fact-check queue; see roadmap 11.z.

## Addendum: one-click update, general pages, review (2026-12-08)

"Update all" on the Intakes page starts one auto run per university with an active
intake in that period (`services/auto_update.py`):

1. Read the sitemap again; take in new course, fees, scholarship, accommodation,
   admissions and general pages (at most 80 general pages per university; links an
   admin marked "ignored" stay ignored).
2. Course pages first, then general pages. A failed page is tried once more.
3. General-page facts (`general_fact`) are joined into the course intakes
   (`services/general_info.py`). A fact must have its quote and numbers on the page.
   It applies to named courses, to a degree level or intake, or to every course.
   A named course that cannot be matched gets nothing and is listed for review.
4. A course's own academic and English requirement beats a general one. Other
   general facts are added after the course page's text; hand-edited fields are
   never touched.
5. The intake PDFs are scraped into **staging only**. A person reviews
   (`GET /course-intakes/review`) and publishes with the existing cutover.

Replaces the earlier automatic write of university requirement fields: values found
by a run now wait as pending proposals until an admin accepts them.

Resume: every 5 minutes (celery beat) and 150 seconds after a worker starts, runs
that are paused, or whose worker died, continue from the first unread page, and a
staging scrape that never produced chunks is started again (3 tries).

Limits: pages that need JavaScript or block robots must still be pasted by hand;
a missing course is only reported, never removed; PDF documents on a university
website are not read.

## Addendum: deleting the data from before the intake system (2026-12-08)

The university page has "Delete old data" (`services/old_data.py`). It hard-deletes, Pinecone
first, every chunk, uploaded PDF, whitelist link and Course Entry of one university that does
not belong to a course intake. The university, its courses and intakes, alumni and student
records stay. Requirement values are cleared only when ticked. The admin has to type the
university's name, and is warned when nothing from the intakes is published yet. If no official
website is saved, the first whitelist link's site is saved before the links go, so course-page
discovery still works. This is the second action besides Purge that hard-deletes, added at the
owner's request.
