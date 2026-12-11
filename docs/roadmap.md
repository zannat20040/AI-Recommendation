# ShabujGlobal AI University Recommendation System
## Engineering Roadmap — Sprint-Wise Build Plan

**Audience:** Backend, frontend, and data/AI engineers building this system.
**Companion doc:** *System Design Report* (architecture rationale, diagrams, non-technical overview).
**This doc:** what to build, in what order, sprint by sprint, with schema and API detail.

---

## 1. How to Use This Document

- Sprints are **2 weeks** each. Adjust to your team's actual velocity — the order matters more than the exact length.
- Each sprint lists tasks by track: **Backend**, **Frontend/Admin**, **Data/AI**, **DevOps/QA**.
- Each sprint ends with a **Definition of Done** — don't move on until it's met.
- Sprints are ordered by dependency, not by team size. If you have separate backend/frontend engineers, many tracks run in parallel within a sprint.
- "Gotcha" callouts (⚠️) mark places where an earlier version of this design had a bug — these are worth reading even if you think the logic is obvious.

---

## 2. Tech Stack

| Layer | Technology | Notes |
|---|---|---|
| Admin Panel + Widget | Next.js + Tailwind CSS | Widget also ships standalone via CDN (Preact/Vanilla JS, Vite-bundled) |
| Backend API | FastAPI (Python) | Single service, internal module boundaries by domain |
| Relational DB | PostgreSQL | Source of truth for all structured/filterable data |
| Vector DB | Pinecone (Serverless) | Two indexes: university content, alumni stories |
| Cache | Redis | Also doubles as the Celery broker — no separate message queue needed |
| Background Jobs | Celery (worker + beat) | Long-running ingestion, report generation, email |
| Session/Interaction Logs | MongoDB | Append-only, not used for anything filterable |
| Scraping | Firecrawl (Node SDK) / Crawl4AI (Python) | Website path only |
| Document Parsing | LlamaParse / GPT-4o structured output | PDF and alumni document extraction |
| LLM (delta-check, extraction) | GPT-4o-mini / Gemma-2-9b | Cheap model, structured JSON output only |
| LLM (final reasoning) | Full-context capable model | Used only at the final recommendation step |
| Email | SendGrid (or Mailgun) | PDF report delivery |
| Validation | Pydantic | All incoming widget payloads |

---

## 3. Architecture Recap (short version)

Four independent layers: **Front Door** (widget/admin UI) → **Backend API** (FastAPI) → **Storage** (Postgres/Pinecone/Redis/Mongo) → **Admin Control Panel** (manages the storage layer).

Two content sources feed the system: **university data** (website scrape or PDF upload) and **alumni data** (uploaded student documents). Both go through human review before anything is stored. University content additionally goes through a **staging → cutover** freshness cycle. Deletion anywhere in the system is **flag-first, purge-later** — nothing is ever removed instantly.

Matching runs in two stages: **Stage 1** classifies the student profile into up to four categories (composable, not exclusive). **Stage 2** checks alumni precedent first, and only falls back to a full university search if no strong alumni match exists.

If any of this is unfamiliar, read the System Design Report first — this document assumes it.

---

## 4. Database Schema (Final, Build This First)

### 4.1 PostgreSQL

⚠️ **Note:** this is the original Sprint 0 draft, kept for historical reference only — it has already diverged from the implemented schema in several places (`min_cgpa_required_masters`/`min_cgpa_required_bachelors` collapsed into one `min_cgpa_required`; `min_ielts_equivalent_required`, `ielts_equivalent_allowed`, and `country` were added later and aren't shown below). **`docs/schema.sql` is the authoritative, current schema — don't build against this block.** Specifically: `min_ielts_required`/`min_pte_required`/`min_cgpa_required` no longer default to a sentinel value as shown below — they default to `NULL` ("never confirmed by a real scrape/PDF delta") as of migration `a7e21d9c4f60`. Sprint 7's hard filter must treat `NULL` on these fields as "unknown, don't filter on this dimension," not as a real threshold value.

```sql
-- ─────────────────────────────────────────────
-- University core record
-- ─────────────────────────────────────────────
CREATE TABLE university_metadata (
    master_university_id       VARCHAR(50) PRIMARY KEY,
    university_name            VARCHAR(255) NOT NULL,
    min_ielts_required         FLOAT DEFAULT 99.0,
    min_pte_required           INT DEFAULT 99,
    min_cgpa_required_masters  FLOAT DEFAULT 4.0,
    min_cgpa_required_bachelors FLOAT DEFAULT 4.0,
    moi_allowed                BOOLEAN DEFAULT FALSE,
    average_tuition_fee_annual_gbp INT DEFAULT NULL,
    average_living_cost_annual_gbp INT DEFAULT NULL,
    scholarship_available       BOOLEAN DEFAULT FALSE,
    max_study_gap_years         INT DEFAULT 0,
    available_intakes           TEXT[],
    available_degrees           TEXT[],
    last_updated                 TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Website links approved for scraping
-- (moved here from Mongo — needs FK cascade)
-- ─────────────────────────────────────────────
CREATE TABLE university_whitelist_urls (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    url                   TEXT NOT NULL,
    normalized_url        TEXT NOT NULL,   -- lowercase, no trailing slash, no query params
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    added_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- PDFs uploaded as an alternative to scraping
-- ─────────────────────────────────────────────
CREATE TABLE university_pdf_sources (
    pdf_id                VARCHAR(50) PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    original_filename     TEXT NOT NULL,
    storage_path          TEXT NOT NULL,   -- local:// in dev, spaces:// in prod
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    uploaded_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Chunks — source-agnostic (URL or PDF)
-- ─────────────────────────────────────────────
CREATE TABLE university_chunks (
    chunk_id              SERIAL PRIMARY KEY,   -- reused directly as the Pinecone vector id
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    source_type           VARCHAR(10) NOT NULL DEFAULT 'url',  -- url | pdf
    source_url            TEXT,                  -- null if source_type = pdf
    pdf_id                VARCHAR(50) REFERENCES university_pdf_sources(pdf_id),  -- null if source_type = url
    data_type             VARCHAR(100),           -- tuition_fees | admission_criteria | accommodation | ...
    raw_chunked_data      TEXT NOT NULL,
    status                VARCHAR(20) DEFAULT 'staging',  -- staging | scraped | flagged
    pinecone_status       VARCHAR(20) DEFAULT 'synced',   -- synced | orphaned  (see §9.3)
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Alumni success records
-- ─────────────────────────────────────────────
CREATE TABLE alumni_profiles (
    alumni_id                    VARCHAR(50) PRIMARY KEY,
    master_university_id         VARCHAR(50) REFERENCES university_metadata(master_university_id),
    enrolled_course               VARCHAR(255) NOT NULL,
    intake                        VARCHAR(50) NOT NULL,
    degree_level                  VARCHAR(50) NOT NULL,
    alumni_previous_major         VARCHAR(255) NOT NULL,
    alumni_cgpa                   FLOAT NOT NULL,
    alumni_ielts_score            FLOAT DEFAULT NULL,
    alumni_moi_accepted           BOOLEAN DEFAULT FALSE,
    alumni_work_experience_years  INT DEFAULT 0,
    alumni_publications_count     INT DEFAULT 0,
    alumni_study_gap_years        INT DEFAULT 0,
    alumni_tuition_budget_paid    INT NOT NULL,
    alumni_got_scholarship        BOOLEAN DEFAULT FALSE,
    alumni_scholarship_amount     INT DEFAULT 0,
    alumni_original_pref_countries TEXT[],
    alumni_visa_rejection_history  TEXT[],
    raw_success_story_text         TEXT NOT NULL,   -- AI-written, anonymized
    status                         VARCHAR(20) DEFAULT 'active',  -- active | flagged
    created_at                     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

⚠️ **Gotcha:** `chunk_id` is a plain auto-increment integer, not a content hash. Freshness is handled by the staging/cutover **status** field, not by deterministic overwriting — don't reintroduce hash-based IDs, it'll conflict with the cutover logic in §4.3.

### 4.2 Pinecone

**University index** — one vector per chunk:
```json
{
  "id": "<chunk_id>",
  "values": [ /* 1536-dim embedding */ ],
  "metadata": {
    "master_university_id": "univ_aston_001",
    "chunk_id": "1042",
    "status": "scraped"
  }
}
```

**Alumni index** — one vector per alumni record, embedding the success story text:
```json
{
  "id": "<alumni_id>",
  "values": [ /* embedding of raw_success_story_text */ ],
  "metadata": {
    "alumni_id": "alm_9942"
  }
}
```

⚠️ **Gotcha:** the alumni index intentionally holds **no** GPA/IELTS/budget fields — those live only in Postgres. Hard-filtering alumni candidates happens in Postgres first; Pinecone is only used for the semantic similarity step on the filtered set.

### 4.3 Status Enum (used identically in Postgres and Pinecone)

`staging` → `scraped` (live) → `flagged` (soft-deleted) → *purged* (hard-deleted, no longer exists)

This one enum drives ingestion freshness, link/PDF removal, and cleanup. Don't invent parallel status fields elsewhere.

### 4.4 Redis Key Convention

```
univ:{master_university_id}:*      -- cached filter/search results for a university
search:{query_hash}                -- cached hard-filter query results
```
On any metadata write, purge all keys under `univ:{id}:*` (SCAN + DEL, or pub/sub invalidation). Never let a stale cache outlive a cutover.

### 4.5 MongoDB Session Log (unchanged shape)

```json
{
  "session_id": "sess_2026_sg_8923",
  "timestamp": "2026-07-13T19:30:00Z",
  "student_profile": { "...": "..." },
  "assigned_categories": ["B", "D"],
  "ai_final_recommendations": [ { "...": "..." } ],
  "status": "email_dispatched"
}
```
Append-only. Never queried for filtering — if you find yourself wanting to filter on this collection, that data belongs in Postgres instead.

---

## 5. Phase Overview

| Phase | Sprints | Goal |
|---|---|---|
| 0. Foundation | 1 | Infra, schema, skeleton services running |
| 1. University Ingestion | 2 | Website + PDF paths, chunking, staging storage |
| 2. Freshness + Admin Panel | 2 | Cutover lifecycle, all 6 admin actions |
| 3. Alumni Pipeline | 1 | Upload → extract → review → store |
| 4. Matching Engine | 2 | Category matrix, hard filter, alumni-first search |
| 5. Delivery + Hardening | 2 | Caching, background jobs, testing, launch |

**10 sprints ≈ 20 weeks.** Compress by running Frontend/Admin tasks a sprint ahead of the Backend tasks they depend on, once the API contract is agreed.

---

## 6. Sprint-by-Sprint Plan

### Sprint 0 — Foundation & Infrastructure

**Goal:** every service boots, every data store is reachable, schema exists.

- **Backend:** FastAPI skeleton, project structure by domain (`ingestion/`, `alumni/`, `matching/`, `admin/`). Health-check endpoint hitting all four data stores.
- **Data/AI:** Provision Pinecone (2 indexes: `university`, `alumni`). Confirm embedding model + dimension.
- **DevOps:** Postgres, Redis, MongoDB provisioned (dev + staging). CI pipeline (lint, test, deploy). Secrets management for API keys (Firecrawl, OpenAI, Pinecone, SendGrid).
- **Backend:** Run schema from §4.1 as the first migration. Set up a migration tool (Alembic) from day one — you will alter this schema constantly in the next few sprints.

**Definition of Done:** a blank FastAPI app deploys to staging, connects to all 4 stores, and passes a smoke test.

---

### Sprint 1 — University Ingestion: Website Path

**Goal:** admin can submit a domain, review discovered links, and whitelist them.

- **Backend:** `POST /universities` (create entity + `master_university_id`). `POST /universities/{id}/discover-links` — triggers Firecrawl/Crawl4AI sitemap scan, returns link tree.
- **Backend:** Regex-based `data_type` auto-tagging (fees→tuition_fees, admission/ielts→admission_criteria, accommodation/hostel→accommodation).
- **Backend:** `POST /universities/{id}/whitelist` — accepts selected URLs, writes to `university_whitelist_urls` with normalized URL (strip protocol variance, trailing slash, query params).
- **Backend:** `GET /universities/{id}/whitelist` — used by the "Discover/Sync Links" admin action to pre-check already-whitelisted links against a fresh scan.
- **Frontend/Admin:** Entity creation form. Link tree view with checkboxes. "Sync Links" flow (diff against existing whitelist, pre-check greens).
- **QA:** Test URL normalization against real-world variants (http vs https, trailing slash, `?ref=` params) — this must treat all of these as the same link.

**Definition of Done:** submitting a real university domain produces a reviewable link list, and selected links persist correctly with no duplicates on re-scan.

---

### Sprint 2 — University Ingestion: Chunking, Metadata, Staging

**Goal:** whitelisted content becomes chunks and metadata, sitting safely in `staging`.

- **Backend:** Scrape job (Celery task) — pulls text/markdown from whitelisted URLs only.
- **Backend:** Chunking logic — break scraped text into logical pieces, write to `university_chunks` with `status = 'staging'`.
- **Data/AI:** Delta-check LLM call — compares new chunk against current `university_metadata` row, returns only changed fields as JSON. Apply the **minimum-wins** rule for GPA/IELTS only when comparing *same-scrape-cycle* values — see §9.1 for the freshness gotcha this replaced.
- **Backend:** Metadata field updates write to a **staging copy** of the university_metadata row, not the live row directly (needed for Sprint 3's atomic cutover).
- **Data/AI:** Pinecone upsert — chunk embedding + metadata (`master_university_id`, `chunk_id`, `status: staging`).
- **QA:** Verify a single whitelisted page produces the expected `data_type`, chunk count, and staging status — nothing should be visible to search yet.

**Definition of Done:** a full scrape cycle for one university produces staged chunks + staged metadata, completely invisible to any live query.

---

### Sprint 3 — PDF Path + Freshness Cutover

**Goal:** PDF becomes an equal alternative to website scraping, and staged content can safely go live.

- **Backend:** `POST /universities/{id}/pdf` — file upload, stored via storage abstraction (`local://` dev, `spaces://` prod). Insert into `university_pdf_sources`.
- **Data/AI:** PDF heading/section splitter. Per-section review payload (mirrors the link-tree review UX, but for document sections).
- **Backend:** `POST /universities/{id}/pdf/{pdf_id}/select-sections` — same role as whitelisting, writes selected sections forward into the chunking pipeline from Sprint 2 (chunking must now branch on `source_type`).
- **Data/AI:** Per-chunk `data_type` classification for PDF content (regex won't work here — no URL to inspect). Use a lightweight LLM classification call.
- **Backend:** **Cutover job** — per university, per URL/PDF-section:
  - Completeness check: every selected source must have a successful staged chunk before cutover is allowed.
  - Atomic status flip: `scraped` → `flagged` (old), `staging` → `scraped` (new) — single Postgres transaction.
  - Pinecone status flip confirmed **before** Postgres commits (see §9.2 for why the order matters).
  - Bounded retry (3 attempts) on partial failure; full revert to old state if still failing, with an alert.
  - Per-university lock (`rescrape_in_progress` flag) to block duplicate concurrent runs.
- **QA:** Simulate a partial failure (kill one chunk mid-scrape) and confirm cutover correctly refuses to proceed and old data stays live.

**Definition of Done:** re-scraping a university with one broken page does not corrupt live data; a clean re-scrape correctly replaces old content with zero downtime.

---

### Sprint 4 — Admin Control Panel (Actions 1–6)

**Goal:** every action from the design report's admin panel table is live and safe.

| # | Action | Backend task |
|---|---|---|
| 1 | Delete Entity | Pinecone bulk delete by `master_university_id` **first**, confirm, then `DELETE FROM university_metadata` (cascades via FK to chunks/whitelist/pdf_sources). Alumni PII gets a separate immediate hard-delete path — do not route it through flag/purge. |
| 2 | Scrape/Re-scrape | Per-URL/per-section checkbox trigger, reuses Sprint 2/3 pipeline. Auto-detects first-scrape vs. re-scrape per item (existing chunk row for that source? → re-scrape path). |
| 3 | Remove Link | Whitelist row → `status = 'removed'`. Cascade: related chunks + vectors → `status = 'flagged'`. No physical delete here. |
| 4 | Restore | Flip `flagged` → `scraped` directly. No re-embedding — the vector already exists in Pinecone. |
| 5 | Clean Up (Purge) | Hard-delete everything `status = 'flagged'`. Pinecone first, then Postgres. If Pinecone delete fails, mark row `pinecone_status = 'orphaned'` instead of deleting the Postgres row — retry later. |
| 6 | Discover/Sync Links | Re-run link discovery from Sprint 1, diff against current whitelist, surface new/removed links for admin review. |

- **Frontend/Admin:** Six action buttons per university entity, each with per-item checkboxes where relevant (2, 3, 6). Confirmation modal for irreversible actions (1, 5).
- **QA:** Double-click every button — confirm the per-university lock prevents duplicate runs, and confirm action 5 never fires without an explicit confirmation step.

**Definition of Done:** an admin can fully manage a university's lifecycle (create → scrape → edit → remove → restore → purge → delete) without touching a database console.

---

### Sprint 5 — Alumni Data Pipeline

**Goal:** past student outcomes become searchable, anonymized success records.

- **Backend:** `POST /alumni/bulk-upload` — accepts a batch of files (resume, SOP, transcripts) from the CRM export.
- **Data/AI:** Two-pass extraction:
  1. PII strip pass (name, email, phone) — deterministic (regex + NER), **before** any LLM call, not instead of one.
  2. Structured extraction pass (GPA, IELTS, work experience, budget, study gap, visa rejection history) → flat JSON matching `alumni_profiles` columns.
- **Frontend/Admin:** Review Modal — pre-filled form from the extraction pass, staff corrects and confirms.
- **Frontend/Admin:** Outcome mapping screen — dropdown selection of university/course/intake the student was accepted into.
- **Data/AI:** AI-generated success story (short narrative text) from the confirmed profile — this is what gets embedded, not the raw documents.
- **Backend:** Storage split — full row to `alumni_profiles` (Postgres), only `alumni_id` + story embedding to the Pinecone `alumni` index.
- **QA:** Confirm no name/email/phone survives into either the stored profile or the success story text. This is a hard requirement, not a nice-to-have — test with real sample documents, not synthetic ones.

**Definition of Done:** uploading a real (anonymizable) student file batch produces reviewed, storage-split alumni records with zero identifiable information at rest.

---

### Sprint 6 — Student Widget + Category Matrix (Stage 1)

**Goal:** a submitted student profile gets correctly classified before any search happens.

- **Backend:** Pydantic schema for `StudentProfilePayload` (as specified — required core academic fields, optional preference fields, nested `EnglishTestSchema` / `WorkExperienceSchema`).
- **Backend:** Minimum threshold check — reject/pause incomplete submissions before they reach the category logic.
- **Backend:** Category matrix evaluator — **all four categories checked independently and combined**, not routed exclusively:
  - A: all data present → straight to hard filter.
  - B: missing English score → check past-education country → Waived, else check MOI, else `Conditional Admission Pathway` flag (never invent a score).
  - C: missing budget/country → flag for 3-bracket search (High/Moderate/Low-No-Tuition) in Stage 2.
  - D: visa rejection on record → negative filter flag for the rejected country.
- **Frontend:** Widget script (CDN-hosted, single `<script>` embed), chat-style profile intake.
- **QA:** Test a profile that should hit **two** categories at once (e.g., missing IELTS *and* a visa rejection) — confirm both sets of rules apply together, not just the first match.

**Definition of Done:** any incoming profile — however incomplete — produces a correct, combined set of matching rules with no silent assumptions.

---

### Sprint 7 — Matching Engine (Stage 2)

**Goal:** alumni-first search with a scored fallback to university-wide search.

- **Backend:** Combined hard filter — merges all Stage 1 category rules (country, budget, min IELTS/CGPA, negative filters) into one query, applied once.
- **Backend:** Alumni search — hard filter runs against `alumni_profiles` in Postgres first (candidate ID set), then vector similarity against those candidates' embeddings in the Pinecone `alumni` index.
- **Backend:** Threshold decision — best alumni match ≥ 75–80% → treat as strong precedent, skip university-wide search entirely.
- **Backend:** Fallback path — below threshold → hard filter + vector search against the `university` Pinecone index, take top 5 candidates.
- **Data/AI:** Final reasoning call — single precedent → AI writes a justification; top-5 → AI reasons through and ranks all 5. Full chunk/story context goes into this call, not just metadata.
- **QA:** Test the threshold boundary explicitly (74% vs 76% alumni match) — confirm the fallback path triggers correctly on either side.

**Open question, still unresolved (see §9.8):** should the alumni-precedent hard filter also weigh nationality/current-residence-country? The student widget now collects `nationality`/`current_residence_country` (both flows, added 2026-07-28) — but collecting the data is a separate decision from using it here. Whether Stage 2's hard filter should actually weigh them is NOT decided by that addition; revisit here if this sprint's design wants it, don't assume collecting the fields also answered this question.

**Definition of Done:** given a student profile with a known strong alumni precedent, the system returns that pathway without ever touching the university-wide index; given one with no precedent, it correctly falls back and ranks 5 results.

---

### Sprint 8 — Caching + Program-Level Accuracy

**Goal:** fast repeat queries, and matching that doesn't cross program boundaries.

- **Backend:** Redis cache layer on hard-filter and search results, keyed per §4.4. Cache invalidation wired into every metadata write (Sprint 2/3/4 code needs a follow-up here).
- **Data/AI:** Add `detected_program_tags` to the chunking step (Sprint 2) — chunks get tagged with the program(s) they actually discuss. Retroactively backfill existing chunks if any exist in staging/prod by this point.
- **Backend:** Wire program tags into the Pinecone metadata filter at query time, so a "MSc Data Science" query can't surface a "MSc Finance" chunk as if it were relevant.
- **QA:** Confirm cache invalidation — update a university's tuition fee, immediately re-query, and verify the new value is returned (not a stale cached one).

**Definition of Done:** a repeated identical query is measurably faster on the second call, and cross-program leakage in search results is gone.

---

### Sprint 9 — Background Jobs & Delivery

**Goal:** instant chat response, with full report and logging happening asynchronously.

- **Backend:** Celery task — on a completed recommendation, write the full session (profile + categories + final recommendations) to MongoDB per the §4.5 schema.
- **Backend:** PDF report generation (student + counselor facing) from the same session object.
- **Backend:** SendGrid integration — email dispatch, retry on failure, status tracked back on the session record.
- **Backend:** Widget response streams instantly from the Stage 2 result; the Celery task fires in the background and does not block the chat reply.
- **QA:** Load-test the async path specifically — confirm a burst of submissions doesn't block instant chat replies while background jobs queue up.

**Definition of Done:** a student sees their answer in the chat immediately; the PDF report and log entry land within an acceptable delay (define an SLA, e.g. under 2 minutes) without affecting chat latency.

---

### Sprint 10 — Testing, Hardening, Launch

**Goal:** production-ready under real load, with known edge cases covered.

- **QA:** Concurrency test — 500+ simulated live users, confirm cache + Celery queue absorb load without dropped requests.
- **QA:** Run the full edge-case checklist in §7 below.
- **Backend:** Security pass — confirm PII stripping (Sprint 5) holds under adversarial test documents; confirm admin endpoints are auth-gated.
- **DevOps:** Production environment provisioned, secrets rotated from dev/staging values, monitoring + alerting wired to the bounded-retry failure paths (Sprint 3, Sprint 4 action 5).
- **All:** Staging → production rollout, smoke test every admin action and the full student flow end-to-end on real data.

**Definition of Done:** system is live, monitored, and every scenario in §7 has been manually verified at least once in staging.

---

## 7. Edge-Case Checklist (test these explicitly — don't assume)

- [ ] Re-scraping a university with one page returning a 404 does not block the other pages from going live.
- [ ] Double-clicking "Scrape" (or a slow UI + impatient admin) does not start two concurrent jobs for the same university.
- [ ] Deleting a whitelist link does **not** delete its already-scraped chunks (flag only).
- [ ] Removing a PDF cascades the same way a removed link does.
- [ ] A Pinecone delete that succeeds but a Postgres delete that fails leaves the row `orphaned`, not silently stuck.
- [ ] Cutover mid-failure leaves the **old** data live, never a partial mix of old and new.
- [ ] A student profile matching categories B and D simultaneously applies both rule sets, not just one.
- [ ] Alumni match scoring exactly at the 75–80% boundary is tested on both sides.
- [ ] No name, email, or phone number survives into any stored alumni record or success story.
- [ ] A cross-program search (e.g. querying for MSc Finance) never returns a chunk that only discusses MSc Data Science.
- [ ] Updating a university's fee immediately invalidates any cached result for that university.
- [ ] Instant chat reply latency is unaffected by a backlog in the background report/email queue.

---

## 8. API Endpoint Reference (consolidated)

| Method | Endpoint | Sprint | Purpose |
|---|---|---|---|
| POST | `/universities` | 1 | Create university entity |
| POST | `/universities/{id}/discover-links` | 1 | Scan domain, return link tree |
| POST | `/universities/{id}/whitelist` | 1 | Save selected links |
| GET | `/universities/{id}/whitelist` | 1 | Fetch current whitelist (for sync diff) |
| POST | `/universities/{id}/scrape` | 2/4 | Trigger scrape/re-scrape on selected items |
| POST | `/universities/{id}/pdf` | 3 | Upload PDF |
| POST | `/universities/{id}/pdf/{pdf_id}/select-sections` | 3 | Save selected PDF sections |
| POST | `/universities/{id}/cutover` | 3 | Trigger staging → live swap |
| DELETE | `/universities/{id}` | 4 | Hard delete entity (cascade) |
| POST | `/universities/{id}/whitelist/{url_id}/remove` | 4 | Flag a link + cascade |
| POST | `/universities/{id}/restore` | 4 | Un-flag item(s) |
| POST | `/universities/{id}/purge` | 4 | Hard-delete flagged items |
| POST | `/alumni/bulk-upload` | 5 | Upload alumni documents |
| POST | `/alumni/{id}/review` | 5 | Confirm/correct extracted profile |
| POST | `/alumni/{id}/outcome` | 5 | Confirm accepted university/course/intake |
| POST | `/widget/submit-profile` | 6 | Student profile intake |
| POST | `/match/recommend` | 7 | Run Stage 1 + Stage 2, return recommendation |

---

## 9. Design Gotchas Worth Remembering

These came up during architecture review — keep them in mind while implementing, since each one looks "obviously fine" until you hit the specific failure case.

**9.1 — Freshness is time-based, not value-based.**
Don't keep "the lowest score ever seen" as a permanent rule. If a university raises its IELTS requirement, the system must pick up the *new* value, not cling to an old lower one forever. The staging/cutover cycle (Sprint 3) is what fixes this — always trust the most recent successful scrape, never the historical minimum.

**9.2 — Pinecone before Postgres, always, on every delete path.**
Postgres is the recovery ledger. If you delete the Postgres row first and the Pinecone delete then fails, you have an orphaned vector with nothing pointing back to it — unrecoverable. Delete Pinecone first; if that fails, the Postgres row is still there to retry against.

**9.3 — `pinecone_status = 'orphaned'` is not optional.**
Without this flag, a failed Pinecone delete just leaves a silently stale Postgres row with no way to know it needs a retry. Build the reconciliation job in Sprint 4 alongside the purge logic, not as an afterthought.

**9.4 — Program-level tagging matters more than it looks like it should.**
A university-wide hard filter is a *coarse* pass — it tells you the university is plausible, not that the specific program matches. Without chunk-level program tags (Sprint 8), the AI's final reasoning step can confidently cite the wrong program's requirements, because the retrieved chunk was never checked for program relevance in the first place.

**9.5 — Alumni index has no filterable fields on purpose.**
Don't be tempted to add GPA/IELTS to the alumni Pinecone metadata "for convenience." The hard filter for alumni candidates must run in Postgres first — this keeps sensitive scores out of the vector store and keeps the filter logic in one place (Postgres), not split across two stores.

**9.6 — A student profile is never single-category.**
Resist any implementation shortcut that routes a profile to "the first matching category and stops." All four checks are independent and combine. This was a real bug caught during design review — the fix is cheap now, expensive to patch after Stage 2 is built on top of the wrong assumption.

**9.7 — Whitelist/PDF-section removal is a flag, not a delete, by default.**
Only the dedicated Purge action performs a hard delete. If a removal action in your implementation ever directly touches `university_chunks` or Pinecone, that's a sign the flag/purge separation has been short-circuited — go back and fix the call path instead of the symptom.

**9.8 — the widget now collects `nationality`/`current_residence_country` (2026-07-28); whether Stage 2's hard filter actually weighs them is still a separate, unresolved question.**
`alumni_profiles` gained `alumni_nationality` and `alumni_current_residence_country` columns after this document's original schema draft (§4.1), to support potential nationality-aware alumni-precedent matching — e.g. visa-approval-rate variance by nationality/residence, a real signal independent of academic profile. The student widget's `StudentProfilePayload` (Sprint 6) deliberately did **not** collect equivalent fields at first: assessed and explicitly deferred, not overlooked (see git history/this section's prior wording for that reasoning). That deferral has now been explicitly un-deferred by decision: both widget flows (chat + document-upload, migration `e2b9a71f4c86`) collect `nationality`/`current_residence_country`, additive and nullable, with zero change to Stage 1's category-matrix evaluators. **This resolves only "does the widget collect it," not "should the hard filter use it"** — Sprint 7's combined hard filter (above) still only lists country/budget/IELTS-CGPA/negative-filters as dimensions; nothing nationality-related has been wired into it. If Stage 2's alumni-precedent search ends up wanting to compare a live student's nationality/residence against alumni outcomes, the data now exists to support that without further schema work — but don't assume that consumption decision was also made just because collection was.

**9.9 RETRACTED (2026-07-29):** Originally reported as a £ → � scraped-text encoding corruption. Re-investigated with real byte-level verification — confirmed a **MISDIAGNOSIS, not a real bug**. All 119 chunks containing £ across all 5 universities use correct UTF-8 (`U+00A3`, bytes `\xc2\xa3`). The "�" was a Windows Git Bash terminal rendering limitation (same artifact class independently caught and correctly identified during the Sprint 7 tone-refinement verification round), not a data or pipeline issue. No scraping-pipeline fix needed. Retracted so this isn't re-investigated again.

**9.10 — admin design-system docs/comments have drifted from the real applied styles (logged 2026-07-29), not yet fixed.**
Two confirmed instances, found while checking whether `/alumni` and `/universities/[id]` had actually been redesigned: (1) `docs/design-tokens.md` still documents the original light "Editorial Global Academia" palette (`#FAFAF8` paper, `#143C2B` emerald primary) — never updated after commit `3a9d69a` ("apply Indigo Nightshift dark palette to design tokens") flipped the real tokens to dark; `frontend/admin/src/lib/tokens.ts`'s `ink: "#1C2321"` is similarly stale, since `frontend/admin/src/app/globals.css` has the correct, deliberately-flipped `#e4e4f0` (its own comment explains the flip, needed for light-on-dark legibility) but the TS "mirror" was never updated to match. (2) `frontend/admin/src/app/layout.tsx` has a comment claiming "/alumni and /universities/[id] keep their existing Fraunces/Inter look unchanged" — real-checked against both pages' actual `<h1>` elements, which use `style={OUTFIT}` (`var(--font-outfit), sans-serif`), identical to "/"'s headline treatment; the comment is simply wrong as of the `7e02405` redesign. Fix for each: update `design-tokens.md`/`tokens.ts` to the real dark values already live in `globals.css`, and correct or remove the layout.tsx comment. Same recurring "doc says X, code does Y" pattern as §9.9 above and the CLAUDE.md non-negotiable-rules reference to `/docs/gotchas.md` (that file doesn't exist — the real content lives in this same §9) — worth one consolidated cleanup pass across all of these eventually rather than each fixed piecemeal. Low urgency: doesn't affect runtime behavior, only the accuracy of the docs/comments for a future reader. Not fixed now — backlog only.

**9.11 — `university_match_threshold` (0.85) was calibrated against a content-rich minority; real scale is now dominated by thin-content universities (logged 2026-07-30), not yet re-verified.**
Sprint 7's threshold was measured against the 5 original scraped universities — content-rich, one alone carrying 230+ chunks. Sprint 9's Excel bootstrap-import (275-row HSEDU rollup) has since gone live: real-confirmed post-import, 202 of the system's 207 universities (97.6%) now have only 1–5 live chunks each (avg 2.7), sourced from a single narrative blob per import row rather than a real multi-page scraped site. Whether a query can plausibly score ≥0.85 against a 2-chunk university behaves very differently than against a 230-chunk one — this is unverified, and the threshold was never tuned against anything resembling this content density. Not fixed now: needs a real re-calibration pass using the same method as the original Sprint 7 measurement (real test queries against real thin-content universities, measure the actual score distribution), scheduled once the full 275-row import settles (some rows were still `skipped_rate_limited`/unresolved as of this logging — see the Sprint 9 import report). Flagging as prioritized follow-up, not a low-urgency cleanup item like §9.10: the real data distribution is now dominated by the untested case, not the tested one.

**9.12 — ~536/618 (86.7%) Excel-imported chunks have empty `detected_program_tags`; real investigation confirms two layered causes, not one (logged 2026-07-30, numbers re-confirmed 2026-07-30 after the Sprint 9 import's final resume added more chunks), not yet fixed.**
Original logging measured 470/547 (85.9%) against a snapshot taken before the Sprint 9 import's last 46-row resume completed; re-querying after that resume shows 536/618 (86.7%) — the scale grew because the resume's own chunk-tagging calls degraded further under the same quota pressure, consistent with cause (b) below, not a new or different issue. Real Postgres query (zero LLM calls) against all 618 Excel-sourced live chunks: 0 NULL, 536 empty array, 82 genuinely tagged. Splitting the (original 470-chunk sample's) empties by two real, distinct causes: (a) a genuine **~79% baseline empty-rate** — the earliest-created quartile of these chunks (created_at-ordered) sits at 79.4% empty, closely matching Sprint 8 Part B's own real backfill baseline (~75% empty across the original 5 scraped universities) — most of this is real "no specific program mentioned" content, not a defect. (b) **Real rate-limit-driven degradation layered on top** — a monotonic climb across creation-time quartiles, 79.4% → 83.1% → 87.5% → 93.5% (earliest to latest), tracking quota exhaustion over the multi-run, multi-key Sprint 9 import effort, not content (Excel row order has no reason to correlate with how program-specific a university's content is; a clean, time-correlated climb is not explained by genuine baseline emptiness alone). `classify_chunk_programs_or_empty`'s fail-open design (Sprint 8 Part B) means a rate-limited tagging call silently degrades to `[]` with no visible error — exactly the intended behavior for keeping scrapes/imports from crashing, but it means a real portion of these empty chunks are silently under-tagged, not genuinely untagged. Not fixed now: needs a targeted re-tagging pass (re-run `classify_chunk_programs_or_empty` against currently-empty-tagged Excel chunks specifically, not a full re-import) once quota is reliably available. Real consequence, not just a data-quality nit: this compounds Sprint 8 Part B's cross-program-leakage fix (the fuzzy re-rank in `matching.py`) being less effective on the new 202-university data than intended, since an under-tagged chunk is never penalized by that re-rank regardless of whether it's actually off-topic.

**Addendum (2026-07-30): the first real re-tag attempt hit a scoping bug and burned quota on the wrong population.** `backfill_chunk_program_tags.py`'s new `--target-empty` mode (`_SELECT_EMPTY_TAGGED_CHUNKS`) has no `data_source`/`source_type` scoping — it selects `detected_program_tags = '{}'` system-wide, not just Excel-imported chunks. `ORDER BY chunk_id ASC` means the lowest chunk_ids (the original 5 scraped universities, created 2026-07-15–07-27, well before the Sprint 9 import) are always selected first. A real `--limit 250` run confirmed this directly: all 250 processed chunk_ids belonged to `data_source='scraped'`, zero to `'excel_import'` — 250 real Gemini calls (~912s) spent re-classifying already-correctly-tagged original-scrape content (249/250 came back empty again, matching Part B's own genuine ~75-79% baseline — a correct result on the wrong target, not a data problem). Needs a `WHERE`-clause fix before any future retag attempt — join against `university_metadata.data_source = 'excel_import'`, or filter `source_type = 'excel'` directly on `university_chunks` (needs checking which is the more correct/available join, not yet decided). Not fixing now.

**9.13 — `import_report.json`'s `cutover_success`/`chunks_created` fields are unreliable for early rows (logged 2026-07-30), not fixed.**
Real-checked against 3 real excel-imported universities (`de-montfort-university`, `coventry-university-coventry-campus`, `cardiff-metropolitan-university`): the report showed `cutover_success: null, chunks_created: 0` for all three, which looked like a stuck-in-staging failure — but a direct Postgres query showed the opposite: all their chunks are `status='scraped'`, `pinecone_status='synced'` (fully live, cutover genuinely succeeded). Root cause: `chunks_created`/`cutover_success` were added to `ImportRowResult` partway through the Sprint 9 import effort, mid-session; `run_import`'s idempotent-resume design never re-processes or re-serializes a `source_slug` already in `SETTLED_OUTCOMES` (`"imported"` included), so any row imported before those two fields existed in the code permanently carries the Pydantic field defaults (`0`/`null`) rather than a real recorded value — this affects most of the ~91 pre-stall imports and some of the recovery-run imports, not just these 3. Not fixing: `import_report.json`'s `outcome` and `master_university_id` fields remain reliable across the entire file (they've existed since the first version and are written for every row regardless of code version) — only these 2 diagnostic fields are affected, and only for historically-imported rows. `university_chunks.status`/`pinecone_status` in Postgres is the real ground truth for cutover state; the report's `cutover_success`/`chunks_created` should not be trusted as a live signal without a direct DB cross-check.

**9.14 — confirmed real bug: cutover never retires `source_type='excel'` chunks, so a real re-scrape of an Excel-imported university duplicates live content (logged 2026-07-30), not fixed.**
Real-checked directly in code, not assumed. `run_scrape` (scraping.py) never reads `data_source` at all (zero references outside `universities.py`, where it's only ever written at creation) — it has no awareness a university was Excel-imported. `cutover.py`'s `_SELECT_FLIP_SETS_FOR_UPDATE` (the query that decides which live `status='scraped'` chunks get retired to `'flagged'` when a new staging batch is promoted) only matches `source_type = 'url'` or `source_type = 'pdf'` in its retire-old-chunk branch — there is no clause for `source_type = 'excel'`, so an excel-sourced live chunk can never appear in `_flip_once`'s `to_flag` set. Concrete failure scenario: an admin adds a real whitelist URL to an Excel-imported university (Excel import itself never populates `university_whitelist_urls`, so "Refresh data" is a no-op until this happens) and scrapes it — the new url-sourced chunks get promoted to `'scraped'` normally, but the old excel chunk stays `status='scraped'`/`pinecone_status='synced'` forever, untouched. Both end up live and Pinecone-synced simultaneously for the same university, so matching surfaces the old messy Excel narrative text AND the real scraped content together — duplicated, not detect-and-replaced. `data_source` compounds this: it is never updated anywhere in the codebase after creation (confirmed via grep — no `UPDATE university_metadata SET data_source` exists), so it stays `'excel_import'` permanently even after this happens; migration `8f6e083fe5d0`'s own comment ("lets a future real scrape detect-and-replace an Excel-imported row instead of creating a duplicate") describes a mechanism that was never actually implemented. Real fix needed: extend the retire-clause in `_SELECT_FLIP_SETS_FOR_UPDATE` to also match `source_type = 'excel'` whenever any new staging batch is promoted for that university (a full scrape should retire ALL prior live content, excel included, the same way it already does for url/pdf), and flip `data_source` to `'scraped'` in the same transaction once that happens. Not fixing now: deferred until Excel-imported universities are actually re-scraped in practice, which hasn't happened yet (real scrapes so far are limited to the 5 original universities) — tracked here so it isn't silently forgotten before that first real case occurs.

**9.15 — approved-recommendation corpus + 3rd matching tier, explicitly deferred past demo (logged 2026-07-31), not built.**
**UPDATE (2026-08-02, migration `b6f3e08c9a17`): built, per the concrete shape decided below.** `approved_prior_suggestion` is live in `matching.py`'s tier sequence between `alumni_precedent` and `university_fallback`, backed by a real 3rd Pinecone index (`approved-recommendations` — CLAUDE.md now documents 3 indexes, not the 2 referenced in the embedding-decision note below) and `backend/app/services/approved_corpus.py`. `docs/schema.sql` reflects the corpus table. See `docs/architecture.md` for the current, living description of the full 3-tier flow — the historical reasoning below is kept as a record of the deferral decision, not current state.
Part of the admin lead-visibility plan (Phases 1/2 shipped 2026-07-31: full lead + AI-recommendation persistence, admin `/leads` review UI with per-recommendation approve/flag via `student_submission_ai_responses.review_status`). Phase 3 — turning **approved** recommendations into a searchable corpus, wired as a third tier ahead of the generic university-wide fallback (`alumni_precedent` → `approved_prior_suggestion` → `university_fallback` → `no_match`) — was explicitly held back, on architect judgment, for two real reasons: (1) zero rows will have `review_status = 'approved'` by demo time (Phase 2 only just shipped this session, and demo data is manufactured, not organic), so the new tier would be empty/inert and untestable against real data; (2) it requires touching `matching.py`'s tier-selection sequence, which this same session had just finished stabilizing (tone rewrite, near-miss/advisor-mode fallback, pool-count logging) — real regression risk to the demo's centerpiece for a tier that can't even be exercised yet. Not abandoned, deferred with a concrete shape already decided so it isn't re-litigated from scratch later:
- **Corpus schema**: a new table (NOT the existing, still-empty `student_submission_recommendations` join table — that one is "one row per recommended university, source of truth = a rank int," and was always earmarked for this exact future use per its own migration comment) shaped like `alumni_profiles` closely enough to reuse `matching.py`'s existing alumni-side hard-filter/search code paths rather than duplicating them: the approved `student_submissions` row's academic/preference fields, the specific `master_university_id` that was approved (from that response's `ranked_candidates`), and a back-reference to the source `student_submission_ai_responses.id` for provenance/audit.
- **Embedding/Pinecone wiring**: needs a real decision, not assumed — either a 3rd Pinecone index (CLAUDE.md currently documents exactly 2: university, alumni) or a namespace/metadata-filter split within the existing alumni index. Whichever is chosen, the new index's metadata must follow the same "`alumni_id`-only" minimalism the alumni index already enforces (CLAUDE.md non-negotiable) — no GPA/IELTS/budget fields on the vectors themselves.
- **3-tier search sequence**: insert the new tier between `alumni_precedent` and `university_fallback` in `_compute_path_and_candidates` (matching.py) — approved-prior-suggestions are curated, human-vetted precedent, a stronger signal than the raw university-wide corpus but not as strong as a real alumni outcome. Needs its own top-up/dedup handling against whatever the alumni tier already returned, mirroring the existing alumni→university top-up logic rather than inventing a new pattern.
Pick this up once real `approved` rows exist to test against (post-demo, once counsellors have actually used the Phase 2 `/leads` UI) — building it against zero real data now would mean shipping an untested tier into the same pipeline the demo depends on.

**9.16 — confirmed real trust/safety bug: alumni_precedent matched on topic-text similarity only, with zero relationship to the student's real academic credentials (found via real garbage-value testing, 2026-07-31) — Fix 1 (data) and Fix 2 (code) both applied same day.**
Real investigation, triggered by garbage-value testing against the live widget (a student profile with a "Third Class" degree, no CGPA, no English test, name `bdsfh`) reproducibly surfaced a "confirmed, strong match" for `test 2` (`uni-9812a0febccb`) regardless of academic eligibility. Root-caused to two separate, real, layered problems, not one:

*Data problem*: `alm-07782ab57d83` (a real, `pinecone_status='synced'` alumni row under `test 2`) had literal placeholder/test values as its structured fields — `enrolled_course = "DFASDFA"`, `intake = "DASG"` — and its AI-generated `raw_success_story_text` faithfully (and correctly, per the story generator's own job) narrated them verbatim ("...admitted to the DFASDFA course, scheduled for the DASG intake..."). This was real garbage sitting in production-treated data, not a reasoning-call hallucination — the matching/reasoning pipeline was grounding correctly in real (bad) content. A second alumni row, `alm-81efb3b66f09`, had `alumni_cgpa = -0.05` (impossible). **Fix 1**: both rows' `pinecone_status` flipped to `'orphaned'` (a pure data `UPDATE`, reusing the existing `pinecone_status = 'synced'` gate already in `_hard_filter_alumni_candidates` — zero code change). Confirmed via direct query afterward: both permanently excluded from real matching. Only 1 real alumnus (`alm-87002b2a7c7d`, "test 2", `alumni_cgpa = NULL`, `alumni_grade_descriptor = "Merit"`) remains system-wide as of this logging.

*Code problem, the deeper one*: `_build_alumni_candidates` (matching.py) hard-coded `meets_threshold=True` for every alumni-backed candidate unconditionally — real-confirmed via direct code read and reproduction, not assumed. The vector-similarity score gating `alumni_precedent` (`alumni_match_threshold=0.78`) is computed from `_query_text()`'s major/degree-level/country/nationality TEXT, which never includes CGPA or grade at all — so clearing that bar never meant the student's real credentials resembled the alumnus's. Combined with the academic hard-filter predicates being skippable-by-omission (a student who simply doesn't provide `cgpa`/`english_test` gets those predicates dropped from the SQL entirely, not evaluated as a fail), a student with zero real academic data could reproducibly clear every gate. **Fix 2**: `meets_threshold` for an alumni candidate is now a real, computed closeness check — both sides need a real numeric CGPA (percentage-normalized; alumnus's scale inferred via the platform's own recognized `CgpaScale` set, 4.0/5.0/10.0/100.0, since `alumni_cgpa` has no stored scale) within a real 10-percentage-point margin (reasoned, not empirically calibrated — the real alumni corpus is only 2-3 rows, too shallow to measure a real distribution against, unlike `university_match_threshold`'s calibration), plus an additive same-test-type-only English-score check (IELTS 0.5/PTE 5.0/TOEFL 6.0 margins, each reasoned independently off that test's own real granularity/published concordance tables — never a cross-test conversion). Missing data on either side never defaults to "close" — it defaults to the honest-hedge voice.

Real-verified end to end: 3 live garbage profiles (no CGPA/English) now correctly hedge; a genuine strong-vs-weak CGPA comparison against realistic numeric alumnus data (3.6/4.0 alumnus) correctly returns `True` for a 3.8/4.0 student and `False` for a 2.0/4.0 student, same alumnus. **Known live-data gap, not a fix defect**: since the only remaining real alumnus has `alumni_cgpa = NULL` (qualitative-only), no real live alumni_precedent match can currently return `meets_threshold=True` at all — every real result will honestly hedge until a real alumnus with a numeric CGPA exists in the system. Not fixed further now (would require real alumni data this system doesn't currently have) — flagged so it isn't mistaken for the fix not working.

**9.17 — student free-text input can be literal gibberish (not weak-but-real, actual keyboard-mash) — two-layer defense shipped 2026-07-31, one real, known coverage gap remains.**
Distinct from §9.16: that entry is about a student's real, valid, weak-but-honest answers (no CGPA, no English test, a low grade) being over-trusted; this one is about the input TEXT ITSELF being nonsense a real person didn't actually type meaningfully (e.g. name `bdsfh`, course `DFASDFA`). Two complementary layers, deliberately not one:

*Layer 1, regex, Stage 1, before Stage 2/`/matching/search` is ever called*: `widget.py::check_minimum_threshold` now runs `_looks_like_gibberish` (new, roadmap-tracked) against `name`/`previous_major`/`desired_course` only (not every free-text field — fields prone to short, legitimate acronym-like real values, e.g. `previous_degree_level`/`grade_descriptor`, were deliberately excluded to avoid false-positiving on "BSc"/"Merit"). Per-whitespace-token check: a token of 4+ Latin letters with ZERO vowels or ZERO consonants is flagged (catches `bdsfh`, an all-vowel string) — reuses the existing `problems: list[str]` / `status="incomplete"` mechanism already shared by both widget flows (`ClassificationResult.tsx` already renders this, confirmed by reading the component before claiming "no new UI needed" — zero new frontend code required). Real, confirmed limitation caught BEFORE shipping, not after: an early implementation would have misfired on every real Bengali/Arabic/etc. word, since none of their letters are Latin a/e/i/o/u — fixed by exempting any token containing a non-Latin letter entirely (confirmed against this system's own existing Bengali test case, `previous_major="কম্পিউটার বিজ্ঞান"`, and a real accented Latin name, `"José"`, both correctly pass).

*Layer 2, LLM, Stage 2, the same reasoning call, no new LLM call*: real, confirmed gap in Layer 1 — a mixed vowel+consonant scramble (`hdghseee`, `DFASDFA`, `DASG`) contains vowels and consonants, so the regex can't reliably distinguish it from a real short word (a real English word can have a 5-consonant run, e.g. "strengths" — a stricter regex threshold risks flagging real words). Rather than add a second, always-on LLM call, `matching_reasoning.py`'s existing `rank_candidates` structured output gained one new optional field, `data_quality_note: str | None`, with an explicit instruction in `REASONING_SYSTEM_PROMPT` (its own dedicated "DATA QUALITY NOTE" section): flag ONLY when the student's OWN stated profile text looks like nonsensical keyboard-mash, and CRITICALLY never for a weak-but-real answer ("Third Class," MOI-only, a blank field) or an unfamiliar-but-real name/major. Threaded through `RankingResult` → `MatchResult.data_quality_note`, rendered by the widget (`MatchResults.tsx`) as a gentle notice above `opening_message`, never an error — the student's real result still renders below it.

Real-verified end to end: the exact `bdsfh` repro now returns `status="incomplete"` at Stage 1, with `/matching/search` never called (confirmed the wasted LLM call is genuinely avoided for this clear case). `hdghseee` correctly passes Stage 1 (the known regex gap) and correctly triggers `data_quality_note` at Stage 2. Three real legitimate weak profiles (Third Class/no-CGPA/MOI-only; a real low numeric CGPA; a real name with blank optional fields) all passed through both stages with zero false triggers.

**Remaining known gap, not yet closed**: Layer 2 depends on the reasoning call actually running (i.e. real candidates exist to reason over) — a profile whose gibberish causes a genuine `no_match` (empty candidate pool) never reaches `rank_candidates` at all, so `data_quality_note` can't be set for that case (the no_match path's own advisor call, `generate_improvement_advice`/`ADVISOR_SYSTEM_PROMPT`, was deliberately left untouched — out of scope for this pass, same reasoning as not touching §9.16's `_alumni_meets_threshold`). Also still open: a genuinely stronger Tier-2 regex (a small real letter-bigram frequency table, or a tested pip gibberish-detection library) to close Layer 1's own gap independently of the LLM — not attempted tonight given time pressure; the two-layer approach was judged sufficient for the demo.

**9.18 — confirmed real gap: `work_experience`'s `field` sub-value is accepted by the API but never persisted anywhere, system-wide (found 2026-08-01 building the /records "View profile" panel), not fixed.**
`WorkExperienceSchema` (widget.py) has three sub-fields — `years`, `field`, `publications_count` — but `docs/schema.sql`'s `student_submissions` table has no `work_experience_field` column at all, only `work_experience_years` and `publications_count`. Real-confirmed via a direct grep of every INSERT/UPDATE touching this table (`_INSERT_SUBMISSION`, `_UPDATE_SUBMISSION_REVIEW`, `persist_chat_submission`, and both the initial `submit_documents` write and the `review_submission` finalize write): every single one reads `.years`/`.publications_count` off the given `WorkExperienceSchema` and silently never reads `.field` at all. This isn't specific to one flow or one record — it's structural, affects every real student_submissions row in the system, past and future, regardless of which widget flow (chat or document-upload) or which write path (initial submit vs. review finalize) was used. Surfaced concretely while building the admin `/records` "View profile" panel (roadmap.md's admin record-visibility work): the panel correctly shows "Not provided" for this field on every real record, because there is genuinely nothing to show — not a display bug, a real absence all the way down to the schema. Not fixed now (would need a real migration adding the column plus wiring it through every read/write site above) — flagged so a future "why does this always say Not provided" investigation doesn't have to re-discover this from scratch.

**9.19 — `pull_prod_data.py`'s scope and its "no redaction, full copy" decision are Postgres-only; MongoDB is a known gap, not addressed on purpose (logged 2026-08-01), not an action item now.**
Confirmed via direct grep across `app/`: MongoDB currently holds zero real data of any kind — the only code that ever touches it is `check_mongo()` (`app/services/health.py`), a bare `mongo.admin.command("ping")`, no collection is ever read or written anywhere. `MONGO_DB=ai_recom_logs` and CLAUDE.md's "MongoDB (logs only)" describe the *intended* future purpose, not current reality — `widget.py`'s own comments confirm real student PII "would then land in Mongo verbatim" only once Sprint 9's session logging is actually built, and explicitly note "nothing here persists it yet." The 2026-08-01 dev/prod environment-separation work (`backend/scripts/pull_prod_data.py`, the "copy PII as-is, full dump by default" decision) was scoped and decided entirely against Postgres, where this is real today. When Sprint 9 lands and MongoDB starts holding real student PII, `pull_prod_data.py`'s scope needs extending to cover Mongo collections, and the redaction question needs re-opening in that new context — the existing "no redaction" call doesn't automatically carry over, since it was made for a different data store under different assumptions. Flagging now so this isn't silently forgotten when Sprint 9 actually gets built.

**9.20 — `nginx.conf` has no `default_server` catch-all; an unmatched Host header silently falls through to the api.example.com block (logged 2026-08-03, not fixed).**
The 3-subdomain restructure (api/admin/widget, each its own `server_name` block) removed the old single-domain config's explicit `server_name _;` catch-all. Real-confirmed via a live routing test against the actual config (stand-in containers on a shared Docker network, `Host: totally-unmatched.invalid`): the request returned the backend's own 502 (its upstream port unreachable in that test), matching the two legitimate `api.example.com`/`admin.example.com` results exactly — proving nginx's documented behavior applies here: with no `default_server` marked, the *first* `server` block in the file silently becomes the implicit default for any unrecognized Host. Today that's `api.example.com`, so scanner traffic, typos, or any request with a bogus/missing Host header gets proxied straight to the backend rather than rejected outright. Fix: add a real `default_server` block that returns `444` (connection closed, no response) for anything not matching one of the 3 real subdomains — deferred until Riad's actual subdomain names are chosen, since the block needs to sit alongside (and not shadow) the 3 real ones. Not fixing now — flagged so it isn't forgotten before real production traffic starts.

**9.21 — `celery-worker`'s HEALTHCHECK is a copy-paste of `backend`'s HTTP check; Celery never listens on that port, so it always reports "unhealthy" despite working correctly (logged 2026-08-03, not fixed).**
Found during the admin-RBAC deploy-simulation (real containerized `docker-compose.prod.yml` stack). `docker inspect` confirms `celery-worker`'s healthcheck is byte-for-byte identical to `backend`'s (`curl -f http://localhost:8000/health`) — inherited because both services build from the same image, and `docker-compose.prod.yml` defines no override for `celery-worker`. `celery-worker` runs `celery -A app.worker.celery_app worker`, which never starts an HTTP server, so port 8000 is never listening; the real healthcheck log is a plain `curl: (7) Could not connect to server`, not an application error. Real logs (`docker logs`) confirm the worker itself is genuinely fine: connects to Redis, registers `cutover_university`/`scrape_university`, reports "ready" — `docker ps` just permanently shows it as unhealthy, which would misleadingly page/alarm anyone watching container health in production. Fix: give `celery-worker` its own healthcheck in `docker-compose.prod.yml`, e.g. `celery -A app.worker.celery_app inspect ping`, instead of inheriting the HTTP one. Not fixing now — flagged so it isn't mistaken for a real incident later.

**9.22 — `test_ocr.py` has real test-order-dependent global-state pollution: `TesseractPdfOcr`'s process-global `tesseract_cmd` leaks between tests when `TESSERACT_CMD` is empty (logged 2026-08-03, not fixed).**
Found during the admin-RBAC deploy-simulation's containerized regression run (982/983 passing; this was the 1 failure). `test_extract_text_reports_a_clear_error_for_a_missing_binary` deliberately constructs `TesseractPdfOcr("/definitely/does/not/exist/tesseract.exe")` and calls `extract_text()`, which sets the module-global `pytesseract.pytesseract.tesseract_cmd` to that bogus path and never resets it. The later `test_extract_text_runs_real_tesseract_on_a_rendered_page` constructs `TesseractPdfOcr(_configured_cmd)` where `_configured_cmd = Settings().tesseract_cmd`; `ocr.py`'s `_verify_binary_once` only re-pins the global `if self._tesseract_cmd:`, so when `TESSERACT_CMD` is empty (correct in production/containers, where real tesseract is already on `PATH`), the stale bogus value from the earlier test survives and the real-tesseract test fails with a spurious "binary not found." Confirmed via real reproduction: running the same test alone (no earlier tests to pollute state first) passes cleanly. Locally this is always masked because dev machines set `TESSERACT_CMD` to a real absolute path, which is truthy and always overwrites the poisoned global before the check — so it only ever surfaces where `TESSERACT_CMD` is legitimately empty. Fix: the leaking test should reset `pytesseract.pytesseract.tesseract_cmd` in a `finally`/teardown (or the fixture should snapshot/restore it), not fixed now since it's a test-only issue with a proven, understood cause and doesn't affect any real runtime path. Not fixing now — flagged so it isn't mistaken for a real OCR regression later.

**9.23 — confirmed real gap: the widget's upload-flow contact screen computes a real validation error but never displays it (found during Phase 1 unused-code audit, 2026-08-06), not fixed.**
Found while auditing `frontend/widget/src/UploadFlow.tsx` for genuinely dead code: `tsc --noUnusedLocals` flagged `contactError` (line 208) as an unused local. Investigation showed this isn't dead code to delete — `setContactError(...)` is called in 5 real validation branches inside `handleContactSubmit` (missing name, invalid email, no phone country selected, invalid phone), each with a real, specific message string, but the `contactError` *read* binding is never rendered anywhere in the component (contrast with `ChatFlow.tsx`'s own contact step, which renders its equivalent `inputError` at the bottom of its input bar). Net effect: a student who fails contact validation on the upload flow's contact screen sees the form silently refuse to advance with zero visible explanation of why. Left untouched deliberately — Phase 1 of this cleanup pass is unused-code removal only, and deleting `contactError` here would remove the only trace of the intended validation message rather than fix the missing UI wire-up. Fix (future pass): render `contactError` in the contact-phase JSX the same way `ChatFlow.tsx` renders `inputError`.

**9.24 — `e2e/phone-dropdown.spec.ts` asserts stale upload-flow button text: "Upload documents" vs. the real current "Upload and analyse" (found during the zod→valibot widget click-through verification, 2026-08-09), not fixed.**
Found while writing a real Playwright click-through to verify the widget's zod→valibot schema swap (item B of the weight audit) didn't break either flow. `UploadContactStep.tsx`'s real submit button reads `"Upload and analyse"` (confirmed by reading the component directly), but `e2e/phone-dropdown.spec.ts`'s `"upload flow: phone code is manual-only..."` test still does `page.getByRole("button", { name: "Upload documents" })` — text that doesn't exist anywhere in the current UI. Unrelated to the schema swap itself (that verification used its own temporary spec with the correct current text, run once, then deleted); this is a pre-existing drift between the spec and the component, presumably from a copy/rename of the button label sometime after the spec was written. Not run as part of `make test` (Playwright specs aren't wired into the backend suite or a CI step found in this repo), so it wasn't caught automatically. Fix: update the selector in `phone-dropdown.spec.ts` to `"Upload and analyse"`. Not fixing now — flagged so it isn't mistaken for a real regression the next time that spec is actually run.

**9.25 — `backend/.env.example` and `.env.prod.example` still list `ANTHROPIC_API_KEY`/`ANTHROPIC_MODEL` after the Anthropic SDK removal (logged 2026-08-10), not fixed.**
The 2026-08-10 real weight-audit removal of the Anthropic/Claude SDK (confirmed genuinely dead in production — `LLM_PROVIDER` has always defaulted to and been set to `gemini` everywhere in this repo) deleted `anthropic_api_key`/`anthropic_model` from `Settings` (`config.py`) along with the whole `AnthropicStructuredLLM` adapter. It did NOT touch `backend/.env.example` (`ANTHROPIC_API_KEY=`, `ANTHROPIC_MODEL=claude-opus-4-8`, plus the `# Delta-check LLM provider: gemini | anthropic (temporary...)` comment above them) or `.env.prod.example` (same two keys) — both were explicitly out of the approved removal scope for that change. Harmless at runtime: `pydantic-settings`' env-file loading only reads keys that match a real `Settings` field, so these two now-unmatched lines are silently ignored, not an error. Purely a documentation/example-file accuracy gap — a developer copying `.env.example` today would set two env vars that do nothing. Fix: delete both lines (and the now-inaccurate "temporary" framing in the comment above them) from both files. Not fixing now — flagged so it isn't mistaken for a real config requirement later.

**9.26 — admin panel had no `loading.tsx`/`error.tsx` route boundaries anywhere, and two real fetches silently swallowed their error with no loading state (found during the codebase cleanup #10 best-practices audit, 2026-08-10) — fixed 2026-08-10.**
Confirmed via glob: zero `loading.tsx`/`error.tsx`/`not-found.tsx`/`global-error.tsx` files existed anywhere under `frontend/admin/src/app/`. A genuinely thrown render error on any page fell through to Next's bare default error screen, not a branded fallback. Separately, two real fetches had no loading indicator and silently swallowed a failed request, leaving the UI looking normal but wrong: `components/alumni/ReviewModal.tsx` (`api.listUniversities().then(setUniversities).catch(() => setUniversities([]))` — a failed fetch just left the outcome-step university `<select>` empty with zero explanation) and the identical pattern in `app/alumni/page.tsx`. Originally deferred out of cleanup #10 (that pass was scoped to zero-behavior-change fixes only) pending a real design/UX decision on what the new UI should look like.

Fixed same day, once that decision was made: `components/skeletons/Skeleton.tsx` (shared skeleton primitives + 7 composed page-level skeletons, reusing only existing `docs/design-tokens.md` tokens), `app/error.tsx` (on-brand boundary with a real `reset()`-backed "Try again"), `loading.tsx` on all 7 major routes, and a real fix to `RouteGuard.tsx`'s own `if (loading) return null` (discovered mid-implementation: every page here is a `"use client"` component fetching via `useEffect`, not a server Suspense boundary, so `loading.tsx` alone would rarely actually render — `RouteGuard`'s permission-check gate is the loading window that reliably reproduces on every fresh page load, and each page's own ad-hoc spinner is the one that reproduces on every navigation). Both silent-fetch call sites now show a real, visible error with a working Retry. Verified with real CDP network throttling (screenshots at 1440x900/375x812) and a temporary, query-param-gated thrown error to confirm `error.tsx` actually renders and recovers.

---

**9.27 — the Sprint 8/9.x email-OTP unlock (`app/services/otp.py`) was removed 2026-10 and replaced with a shallow/deep depth split + email-gated PDF report — closer to this document's own original Sprint 9 intent than the OTP flow ever was.**
This Sprint's own plan (§6 above) always specified "PDF report generation (student + counselor facing)" and "SendGrid integration — email dispatch" as the real delivery mechanism, with Celery doing the background work. What actually got built instead, sometime around Sprint 8/9 (dated from `otp.py`'s own code comments, not from an entry in this document — no record of the pivot's reasoning was ever written here, a real documentation gap) was a different design entirely: an in-browser 6-digit-code unlock gate, with the provider ending up as EmailJS/Resend rather than SendGrid (see `app/services/email_dispatch.py`'s own docstring on that switch).

Product decision (2026-10): replace the OTP gate with something that both matches the new public/CRM dual-context requirement AND genuinely returns to this document's original PDF+email intent for the public side specifically. New shape: `/matching/search` (public, anonymous) now shows every real candidate always — no locking, no hidden count — but each candidate's reasoning is SHALLOW (a short, honest summary; the single reasoning call in `matching_ranking.py` now produces both a shallow and deep version of every justification/opening/closing field in one call, to avoid doubling the already-scarce shared Gemini rate-limit budget). A student who wants the full depth gives their email; `send_match_report` (new Celery task, `app/services/report_delivery.py`) renders the already-persisted full result as a PDF (`app/services/report_pdf.py`) and emails a download link (never an attachment — EmailJS's free tier, the only provider that delivers to real students today, can't attach files) via a time-limited token (`app/services/report_access.py`). Separately, a NEW live-invoke route, `POST /crm/matches` (same shared-secret gate as every other `/crm/*` route), lets the CRM get the full-depth result directly and immediately for its own internal use — something that didn't exist in either the OTP design or the original Sprint 9 plan, since neither anticipated a second, non-public caller of the matcher. `otp.py`/`otp_result_cache.py` and the 3 OTP routes are deleted outright, not left dangling.

---

**9.28 — follow-up round on the 9.27 report redesign (2026-10): two real xhtml2pdf rendering bugs, a `select_depth` contract leak, and a real `BACKEND_BASE_URL`/`ADMIN_PANEL_BASE_URL` production gap — all fixed same day.**
Two confirmed, reproducible xhtml2pdf (pisa) quirks found via actual rendered-PNG visual inspection, not assumed from reading the CSS: (1) a bordered/background `<div>` wrapping multiple block-level `<p>` children leaks its border onto EVERY child, rendering each sentence in its own boxed line instead of one bordered card — `report_pdf.py`'s `.candidate` card now wraps its content in a single-cell `<table><tr><td>` instead, which xhtml2pdf contains correctly. (2) A full-bleed header using negative page margins (`margin: -0.7in -0.7in ... -0.7in` to extend a colored block edge-to-edge past the page's own margins) renders as several disconnected bars with white gaps cutting through it, not one continuous block — switching the same element from `<div>` to `<table>` did NOT fix this one (same banding reappeared); the actual fix was dropping the negative-margin bleed trick entirely and keeping the masthead inset within the normal page margins. Both are now documented in `report_pdf.py`'s own comments for the next person who touches PDF layout there.

Also found while re-reading `select_depth` (`app/services/matching.py`) against its own docstring: the docstring promises "`_shallow` sibling fields are nulled out of the returned copy," but the per-candidate `RankedCandidate.justification_shallow` field was never actually cleared — every `/matching/search` and `/crm/matches` response was silently carrying a redundant duplicate of the shallow text in that field alongside the real `justification`. Not a depth/privacy leak (it never carried the DEEP text to an unauthorized caller, only a redundant copy of the shallow text that was already being sent), just a wire-payload correctness bug against the function's own contract; fixed by also nulling `justification_shallow` (`""`, the field's non-nullable default) on both the shallow and deep return paths, with a regression test added to `test_matching.py`.

Separately: `BACKEND_BASE_URL` (added in 9.27, used to build the emailed report-download link) was never actually added to `.env.prod.example`/`backend/.env.example`, and was missing from the real `.env.prod` entirely — meaning every report-ready email would have silently linked students to `http://localhost:8000`, unreachable outside the server, until the first real production report request surfaced it. Found and fixed while answering "which env needs changing to deploy." While fixing it, found a second, independent, pre-existing gap in the same file: `.env.prod` had a comment for `ADMIN_PANEL_BASE_URL` but the variable itself was never actually set, meaning admin password-reset emails have also been linking to `localhost:3000` in production this whole time. Both now set to their real values (`https://api-hema.studyuk.today`, `https://aicounsellor.studyuk.today`, per `nginx.conf`'s own `server_name` blocks).

A third gap in the same investigation, more serious than the first two — a real boot-time failure, not just a broken link: `.env.prod` had `FILE_STORAGE_PROVIDER=crm` set, but `CRM_API_EMAIL`/`CRM_API_PASSWORD`/`CRM_API_BASE_URL` (the real CRM login `app/services/file_storage.py`'s CRM upload path needs, see the 2026-10-01 R2→CRM switch entry) were completely absent, not just blank. `validate_production_config` (`app/core/config.py`) would have refused to let the backend start at all on the next production deploy. `.env.prod.example` had the same gap one level up: its own `FILE_STORAGE_PROVIDER` comment said "reuses CRM_API_EMAIL/PASSWORD above," but those lines were never actually written into the file — the exact same "comment promises a variable that was never declared" pattern as the `ADMIN_PANEL_BASE_URL` gap above, just in a different file. Fixed by reusing the same real CRM account's credentials already configured in local `backend/.env` (confirmed with the user first — there is one real CRM account, not separate dev/prod instances, unlike the deliberate Pinecone key split for dev/prod data isolation elsewhere in this document), and verified by actually running `validate_production_config` against the resulting `.env.prod`.

---

**9.29 — admin panel self-service "Forgot password?" (2026-10): closes a real production lockout gap, where the only recovery path required VPS/Dokploy shell access.**
Discovered the hard way: a real production admin forgot their password with no other working session anywhere, and the ONLY password-reset path in the code (`POST /admin-management/users/{id}/reset-password`) required already being logged in as a DIFFERENT admin to trigger it for someone else — `LoginForm.tsx`'s own "Forgot password?" button had been a real, deliberately inert control since 2026-08-06 (`onClick`-less, with a comment explaining the self-serve flow didn't exist yet), so there was no way back in without a developer running `backend/scripts/create_admin_user.py` via `docker exec` on the VPS.

Fixed by adding the missing public half of the existing flow, not a new one: `POST /admin-auth/forgot-password` (new, unauthenticated, rate-limited 5/10min/IP — tighter than login's own 10/10min since this is also an email-enumeration target, not just brute-force) looks the email up via a new `admin_users.get_user_by_email`, and on a match, creates a token via the SAME `password_reset.create_reset_token` + emails it via the SAME `send_password_reset_email` the admin-triggered route already used — genuinely one flow with two entry points, not two parallel implementations. Always returns `{"ok": true}` regardless of whether the email matches a real, active account (same enumeration-prevention posture `verify_login` already documents for login itself) — confirmed via a real curl test that both a real and a nonexistent email produce byte-identical responses. New `/forgot-password` page (`frontend/admin/src/app/forgot-password/page.tsx`) wires the previously-inert button; needed updating in 4 separate places that each hardcoded a `"/login" || "/reset-password"` pathname check (`middleware.ts`'s public-route allowlist, `Sidebar.tsx` twice, `TopBar.tsx` once) to add this third pre-auth route, or the new page would have rendered inside the full logged-in app shell (sidebar + topbar) instead of standalone — caught via an actual Playwright screenshot showing exactly that, before the fix.

Live-verified end-to-end against the real local backend (not just the mocked unit tests): a real admin account's forgot-password request actually produced a working Redis reset token, which actually changed that account's real login credential via `/admin-auth/reset-password` — old password rejected (401), new password accepted (200) — before the test account was cleaned up.

---

**9.30 — `nginx.conf`'s static `proxy_pass` caused a real, repeated production 502 after every redeploy — fixed to self-heal, 2026-10.**
Real incident chain: a production redeploy recreated the `backend` container (new internal Docker IP, as every container recreation gives), and the site went to a persistent `502 Bad Gateway` on both the API and admin-panel subdomains. The backend's own logs showed its internal healthcheck passing (`GET /health -> 200 OK`) continuously the whole time — it was never down. The actual cause: `proxy_pass http://backend:8000;` (a literal hostname, not a variable) only resolves DNS ONCE, at nginx's own startup, and caches that IP for nginx's entire process lifetime. `docker compose up --build` only recreates containers whose image/config actually changed — nginx's own image didn't change just because `backend` did, so nginx was never restarted and kept routing to the old container's now-dead IP. The only fix at the time was a manual `docker compose restart nginx` after every single redeploy, a real recurring operational tax discovered because production was down and the postmortem needed a plain-language explanation of why "the backend is fine but the site is still broken."

Permanent fix: `resolver 127.0.0.11 valid=10s;` (Docker's own embedded DNS server, always at this fixed address inside a user-defined bridge network — no external dependency) plus `set $backend_upstream backend:8000; proxy_pass http://$backend_upstream;` (same for `admin-frontend`) — nginx only re-resolves a hostname per a `resolver` directive when it's a variable, never for a literal string, so this is what actually makes the TTL apply. Verified with a real, isolated reproduction (not just reasoning about nginx's docs): stood up nginx + a stand-in "backend" container on a throwaway Docker network with this exact config, confirmed routing worked, then `docker rm -f`'d the backend container and started a brand-new one under the same name/alias — WITHOUT touching nginx — and confirmed a request 12 seconds later still got a real `200`, not a `502`, proving nginx re-resolved to the new container on its own. Every future redeploy now self-heals within ~10 seconds, no manual restart needed.

(The nginx container itself was separately found to have genuinely crashed during this same incident — unrelated to the DNS-cache mechanism above, root cause not identified — a direct `docker restart` on the container fixed it. The resolver fix above still stands on its own merits for the next ordinary redeploy.)

---

**9.31 — real admin-panel bugs found investigating "site gets slow after scraping, cleanup/refresh take 10-20+ minutes" (2026-10): Purge moved off the blocking request cycle, a missing `stale_lock_takeover` field on `CutoverEnqueueResponse`, and the prod Celery worker pool mismatched the rate limiter's own documented assumption.**
Investigated via a thorough code-reading pass (not live profiling) before touching anything. Confirmed root causes, ranked by how directly they explain the report:

1. **Purge ("Clean up") was the one admin action still awaited directly inside its route handler** — `universities.py`'s old `purge_university` route called `await admin_actions_service.purge_university(...)` and returned the real, final `PurgeReport`, unlike Scrape/Cutover's enqueue-task-id-then-poll pattern. Purge's own work (Pinecone batched delete-then-confirm, 1000 vectors/batch with confirm backoff up to ~15s/batch) can run long for a university with a large flagged/superseded backlog — exactly what accumulates after repeated PDF scrapes — making ONE browser tab's request look hung, which reads as "the site is slow" even though only that one action was actually blocked. Fixed by giving Purge its own Celery task (`purge_university` in `app/worker.py`, same lock-renewal/release shape as `cutover_university`) and converting the route to enqueue + return `202` with a `task_id`, reusing the existing generic `GET /tasks/{task_id}` endpoint (already documented as "reusable for any future async admin action," confirming the whole codebase's intent here) for polling. Frontend (`universities/[id]/page.tsx`) now calls `runTask("Clean up", "purge", ...)` instead of the blocking `run(...)`, with its own `PURGE_MAX_POLL_ATTEMPTS = 150` (5 min — lighter than Scrape's 20-min ceiling, heavier than Cutover's 2-min one, matching Purge's real expected duration band).

2. **A real, independently-confirmed bug found while fixing #1, not caused by it**: `CutoverEnqueueResponse` (the model `POST /universities/{id}/cutover` returns) never declared a `stale_lock_takeover` field, even though `enqueue_cutover` always computed a real value for it and passed it to the model's constructor (`stale_lock_takeover=stale_takeover`). A plain Pydantic `BaseModel` silently drops an unrecognized constructor kwarg instead of erroring, so every real cutover response was missing that key — while the frontend's own `CutoverEnqueueResponseSchema` (`src/lib/api/universities.ts`) had required it the whole time. This means every real "Publish updates" click's response would fail Zod parsing client-side, surfacing as a generic "Publish updates failed" even on a cutover that enqueued correctly server-side — caught because 2 real, pre-existing `test_cutover.py` tests were asserting this exact field and failing with `KeyError`, which looked unrelated to the Purge work until read closely. Fixed by declaring the field (`stale_lock_takeover: bool = False`, matching `ScrapeEnqueueResponse`'s own pattern). Live-verified against the real local backend: the field is now present in the actual HTTP response.

3. **`docker-compose.prod.yml`'s `celery-worker` command had no `--pool` flag**, so Celery defaulted to the `prefork` pool (one child process per CPU core) in production — contradicting `app/services/llm_rate_limiter.py`'s own comment, which explicitly says its process-local (not Redis-backed) `GEMINI_CALLS_PER_MINUTE = 12` limiter is correct specifically because "the Celery worker runs a single `--pool=solo` process." Local dev already uses `--pool=solo` (`docs/local-dev.md`), but prod never did. If the VPS has more than one CPU core, multiple scrape/cutover/purge tasks could run genuinely concurrently, each drawing against its own independent, uncoordinated 12-call/min budget — real aggregate Gemini traffic could exceed the actual shared quota, triggering real 429s and the existing exponential backoff (up to 90s/retry) stacking on top of PDF scraping's already-paced chunk-tagging rate (a large PDF can produce 50-150+ chunks, and 12/min alone is already a real multi-minute wait by design — see `pollTask.ts`'s own `SCRAPE_MAX_POLL_ATTEMPTS = 600` comment, bumped to 20 minutes for exactly this reason on 2026-08-05, a known and accepted trade-off, not itself a bug). Fixed by adding `--pool=solo` to the prod `celery-worker` command, matching the assumption the rate limiter's own code already documents.

All three fixed in the same pass since they surfaced together investigating one user report; #1 and #2 live-verified against the real local backend (purge task genuinely enqueues/polls/completes; cutover response genuinely now includes the field), #3 verified by reading Celery's own default-pool behavior and confirming the flag's absence, not live-profiled on the VPS.

---

**9.32 — scrape speed, the actual lever (2026-10): batch several chunks into ONE LLM call instead of one call per chunk, cutting real call volume ~8x without touching the rate limit or needing more API keys.**
9.31's fix made Purge stop blocking the UI, but the user's real ask afterward was blunter: they don't want an explanation, they want scrape/cleanup/publish to actually finish faster. Adding more Gemini keys (`RotatingStructuredLLM`, each key getting its own independent 12-call/min budget) was offered first — production already has 5 real keys configured (confirmed via `.env.prod`, ~60 calls/min combined already) — but the user declined adding more and asked for a different lever.

The only other real lever that doesn't touch the shared rate limit or need more quota: cut the NUMBER of calls a scrape needs in the first place. `chunk_tagging.py`'s `classify_chunk_programs` was one chunk in, one LLM call, one chunk out — a 50-150-chunk PDF meant 50-150 real calls. New `classify_chunk_programs_batch` sends up to `CHUNK_TAGGING_BATCH_SIZE = 8` chunks in ONE call (each chunk delimited by its own `--- CHUNK N OF M ---` marker in the prompt, a new `ChunkProgramTagsBatch` schema expecting exactly M results back in order) — an 8x reduction in call count for the same chunk volume, independent of and stacking with the existing 5-key rotation.

The real risk batching introduces: the model miscounting, merging, or splitting chunks in its response would silently misalign a tag to the wrong chunk — worse than no tag at all, since matching.py trusts `detected_program_tags` as true per-chunk signal. `classify_chunk_programs_batch` treats any result count that doesn't exactly match the input count as a hard "don't trust this batch" signal and falls back to calling `classify_chunk_programs_or_empty` once per chunk for that batch only (not the whole scrape) — same fail-open philosophy this file's own module docstring already established for a single failed call, just applied one level up. `scraping.py`'s `_classify_chunks_bounded` now groups `chunk_texts` into batches first, then runs batches (not individual chunks) under the existing `CHUNK_TAGGING_CONCURRENCY` semaphore — `insert_staging_chunks`'s per-chunk tag-to-chunk mapping is unchanged, since batch results are flattened back into the original chunk order before reaching it.

Live-verified against the real Gemini API (`gemini-3.1-flash-lite`), not just mocked unit tests — the actual risk here was never "does the code compile," it was "does the real model reliably hold 8 chunks apart and return the right count": sent 8 real, distinct chunks (program-specific and general content mixed) in one call, got back exactly 8 results, each correctly classified (program-specific chunks tagged with the right program name, general content correctly left untagged) — confirming the batch prompt's chunk-isolation instruction holds up against the real model, not just in theory. Full suite (1306+ tests) and the 3 affected real-Postgres smoke test files all green after updating their `classify_chunk_programs_or_empty` monkeypatches to the new batched call shape (4 test files needed this: `test_scraping.py` plus 3 smoke files). The standalone backfill script (`scripts/backfill_chunk_program_tags.py`, re-tags already-live chunks one at a time) was deliberately left unbatched -- a low-frequency manual tool, not the hot path this fix targets.

---

**9.33 — CRM course-import can now be scoped to specific intakes instead of always pulling every course ever entered, including old/closed ones (2026-10).**
Real user request: a bulk import for one upcoming intake was pulling the CRM's entire ~44,630-row dataset every time, including long-closed intakes like "January 2025." The user believed the CRM's own API "probably has a server query option" for this -- rather than assume either way, this was verified empirically against the real live CRM (`app.shabujglobal.com`), the same evidence-over-assumption standard `crm_client.py`'s own module docstring already holds itself to:

- Tried 9 plausible query-param names (`intake`, `intakeName`, `session`, `term`, `intakeId`, etc.) against the real `/course-detail` endpoint. Every unrecognized name silently returned the full unfiltered 44,630-row `total` — the CRM ignores params it doesn't know, it doesn't reject them, so a wrong guess would have looked like "working" while quietly doing nothing. `intakeId` was the one real match: passing a nonsense value (a date-like string) returned `total: 0` — the CRM's genuine empty-result behavior, not a silent no-op.
- Confirmed `intakeId=55` (the real id for "January 2027") against the live API: total dropped from 44,630 to exactly 2,314, and every single returned row's own `intake.name` was "January 2027" -- a real, working, server-side filter, not a client-side discard-after-fetch.
- Found a second real, dedicated endpoint the same way: `GET /intake` (not documented anywhere in this repo before now) returns the CRM's full real intake list -- 42 real intakes, each with `id`/`name`/`status` (`status` is the CRM's own open/closed flag; every 2025 intake is real-confirmed `false`, current/upcoming ones `true`) -- exactly what an admin-facing picker needs, with no need to scan course rows just to discover what intake values exist.
- `intakeId` does NOT reliably support multiple values in one request: array-style (`intakeId[]=a&intakeId[]=b`) gave the CRM's own real `500` server error; comma-joined (`intakeId=a,b`) returned a `total` that matched neither value's own real count (an unreliable, undocumented interpretation, not used). Selecting several intakes instead makes one real, separately-paginated `/course-detail` pull per id and merges the results (de-duplicated by the CRM's own `_crm_course_id`) -- slower than a hypothetical single multi-value request would be, but every number involved was one this was actually confirmed to return.

New `crm_client.fetch_crm_intakes` + `fetch_crm_courses(..., intake_ids=...)` (None keeps the original unfiltered behavior exactly), a new `GET /course-entries/import/intakes` route, and `POST /course-entries/import/sync` now takes an optional `{"intake_ids": [...]}` body (omitted = unchanged). Admin UI (`course-entries/import` page's sync step) gained a real intake picker, open intakes sorted first. Live-verified end-to-end against the real backend + real CRM (not just mocked tests): picking "January 2027" alone produced a real import session with exactly 2,314 rows, matching the earlier manual confirmation exactly, not 44,630. Full suite (1324 tests, 14 new) and a real admin-frontend production build both clean.

**9.34 — course-entry delete split into its own `course_entries:delete` permission key, with a real auto-Purge follow-up so a deleted course leaves no trace, plus removal of the now-redundant manual download UI (2026-10).**
Real request, same CRM-sync cleanup from §9.33: after re-importing with proper intake scoping, the user needed to bulk-delete ~1000+ stale course entries per university created by the earlier unfiltered sync, then wanted that bulk-delete action restricted to admins only, with a genuine guarantee that nothing stayed visible on the university detail page afterward. Three real, separate pieces:

- **Admin-only delete, not just "whoever currently has `course_entries:write`."** `course_entries:write`'s own docstring (migration `e9ad27ed7bcb`) already anticipated a future narrow data-entry role getting PDF-management access without scrape/upload/delete/purge rights — relying on "only admin happens to hold `:write` today" would silently break that plan the moment such a role is created. Added a genuinely separate `course_entries:delete` key (migration `36ea5bdbdff3`, granted to `admin` only, verified via a real upgrade/downgrade/upgrade), and switched `DELETE /universities/{id}/course-entries/{entry_id}` to require it instead of `:write`. Two new DB-backed isolation tests (`test_course_entries_write_alone_cannot_delete`, `test_course_entries_delete_grants_access_to_delete_route`, same real-role/real-session pattern as the existing `course_entries:read` vs `universities:read` isolation tests) prove a `:write`-only role gets a real 403 and a `:delete`-only role genuinely reaches the route.
- **"No trace left" needed a real Purge, not just a bigger hard delete.** A course entry's own row is already a confirmed, real hard delete — but if its PDF had been pushed to the scrape pipeline, the resulting `university_pdf_sources` row could only be *flagged* removed, per the non-negotiable flag-then-Purge rule (§9.2/§9.7) — it would stay live in Pinecone/Postgres until someone remembered to run Clean up separately. The delete route now returns `{"pdf_source_flagged": bool}` instead of a bare 204, and the frontend (`handleDelete`/`handleBulkDelete` in `course-entries/[universityId]/page.tsx`) automatically kicks off the existing async Purge flow (reusing `pollTaskUntilTerminal`/`PURGE_MAX_POLL_ATTEMPTS`/`formatPurgeResult`, the same pattern the university detail page's own Clean up button already uses) whenever any deleted entry had actually flagged a source. A concurrent-run 409 is treated as a soft-fail (toast only) — the flagged source still gets swept on whatever run is already in flight, or the next manual Clean up; this never blocks or fails the delete itself.
- **Removed the manual download UI entirely, since bulk push-to-scrape replaced it as the real workflow.** The per-course "Download PDF" button, the "Download all as ZIP" button, and the whole-university "Downloaded" checkbox (a separate, coarser `university_metadata.course_pdf_downloaded` toggle, not the same thing as the per-course New/Updated badge) are gone from the UI — admins now push courses straight into the scrape pipeline instead of downloading and re-uploading by hand. The backend routes behind them (`GET .../pdf`, `GET .../zip`, `PATCH .../downloaded`) were deliberately left in place, unused but harmless, since only UI removal was requested. This orphaned the New/Updated badge's only trigger (`mark_course_downloaded` was previously called only by those download routes) — fixed by having `push_course_to_scrape` call it too, so pushing to scrape is now the real "I've acknowledged this course" action the badge tracks.

Also fixed in the same pass: `ContentSummary.tsx`'s "No content yet" badge was stretching to the full width of its row instead of hugging its text — root cause was the parent `UniversityRow.tsx` flex-col container's default `align-items: stretch` expanding the single-child `inline-flex` span; fixed with `self-start` on the span itself, not by touching the parent.

**9.35 — confirmed real bug: scraping several PDFs/URLs at once produced blended/averaged-looking Fact-check review values, because they all went into ONE delta-check LLM call together (2026-10) — fixed by scraping one at a time with a real review pause in between.**
Real user report: review values looked different depending on whether sources were scraped one-at-a-time versus all-at-once together, with the user's own hypothesis ("they probably all go to the AI together, so it shows an averaged value") confirmed exactly right, not just plausible. Root-caused in `scraping.py`'s `run_scrape()`: every selected URL's/PDF's content is joined into one `combined_content` string (`"\n\n".join(...)`) and passed to a SINGLE `metadata_delta.extract_metadata()` call — `ExtractedUniversityMetadata`'s fields (IELTS, CGPA, tuition fee, etc.) are single scalars, not lists, so when two sources with genuinely different values are concatenated into one prompt, the LLM is structurally forced to blend/pick one value across both, not report either source's real number. Scraping one source at a time was never broken — it just means `combined_content` only ever held that one source's text.

No backend change was needed to fix the averaging itself: calling `/universities/{id}/scrape` with a single-element `url_ids`/`pdf_ids` list already naturally avoids combining content, since that's the exact mechanism that was broken for multi-select. The real fix is entirely in the frontend's multi-select flow (`universities/[id]/page.tsx`): "Refresh selected" (now "Scrape selected one by one") no longer sends one combined `{url_ids, pdf_ids}` request — it runs a real sequential queue (`runSequentialScrape`), firing one single-item `api.scrape()` call per selected source, polling that one task to completion, then **pausing** (`waitForDeltaFieldsResolved`) until the admin has resolved every Fact-check field that source's own scrape proposed, before automatically moving to the next source. The pause polls `GET /universities/{id}` directly (not through React state/a ref kept in sync by a `useEffect`) specifically to avoid a real race caught during verification: the first pause-check can otherwise run before React has flushed the just-completed scrape's own state update, seeing stale (pre-scrape) data and skipping the pause entirely. A "Reviewing N of M: `<source>`" banner with a Stop button shows progress; the other mutating actions (Get latest data, Publish updates, Remove Excel data, Clean up, Delete) are disabled for the whole queue's duration (not just mid-scrape) to avoid interleaving with Cutover/Purge, while DeltaCard's own Keep/Accept/Edit buttons stay fully interactive during the pause so the admin can actually do the review. One failed item (e.g. a lock-conflict 409) is skipped, not aborted, same resilience pattern as the bulk course-entry loops (§9.34). Verified via a route-intercepted Playwright test (no real scrape/LLM calls spent) against a real university with 2 real whitelist URLs: confirmed exactly 2 separate single-item scrape requests fired (never one combined `{url_ids:[5,6]}` call), with the queue genuinely pausing on item 1's review until the field was resolved before item 2 fired.

**Follow-up same day: "Get latest data" (the no-selection, scrape-everything button) had the identical bug and was initially missed.** The first pass only converted the checkbox multi-select flow ("Scrape selected") to the sequential queue — "Get latest data" still called `api.scrape(id)` with no selection, which backend-side re-scrapes every active whitelist URL + active PDF and combines ALL of their content into the same single `extract_metadata()` call, the exact same averaging bug, just with a wider source set. Caught by the user clicking "Get latest data" and correctly noting it never asked for a one-by-one review. Fixed by building the same `QueueItem[]` from every `status === "active"` whitelist row and PDF row and running it through the same `runSequentialScrape` — "Get latest data" is now just a queue seeded with ALL active sources instead of only the checked ones, same pause-for-review behavior. Side benefit, not the reason for the change: this also means a no-selection re-scrape now only supersedes each re-scraped source's OWN prior staging chunks (the selective-scrape code path) rather than superseding every staging chunk university-wide in one shot (the old full-scrape code path) — consistent with how per-source selective scrapes already behaved. Verified the same way as above (route-intercepted Playwright, no real scrape/LLM calls spent) against a real 2-PDF university: confirmed 2 separate single-item requests, never one combined `{pdf_ids:[a,b]}` call.

**9.36 — "Remove account" on /settings/user-management was a dead button: no onClick handler, no backend route, ever (2026-10, real gap, not a regression).** User report: Suspend/Activate always worked, Delete never did anything. Confirmed by reading the component directly -- the trash icon had a `title`/`aria-label` but genuinely no `onClick` at all, and there was no `DELETE /admin-management/users/{id}` route on the backend to call even if the frontend had wired it. Built both sides: `admin_users.delete_user()` (a real hard delete -- `admin_action_log`/`admin_daily_activity` both already `ON DELETE CASCADE` off `admin_users` per `docs/schema.sql`, so this is schema-safe, no FK violation, though it does clear that user's own activity/audit history along with the account) and the route, gated on the same `admin:manage_users` permission the rest of this router already requires. Self-delete (deleting the account you're currently logged in as) is rejected with a 409 before the service even runs -- a real, easy mistake a confirm dialog alone doesn't fully prevent. Deliberately did NOT add a "can't delete the last account able to manage staff" guard: tried designing one (DB-driven, same real-state-check philosophy as `RoleInUseError`), but it has no way to be tested safely against this shared dev database's many real pre-existing admin accounts without risking disabling one of them mid-test, and it wasn't what was asked for -- Suspend already provides a reversible way to notice "wait, that was a mistake" before anyone reaches for hard delete. Frontend wired the trash icon to the same `confirmAction` toast pattern every other destructive action here already uses.

Caught and fixed a real environment-hygiene bug while live-verifying this: the first "kill and restart uvicorn" of this session only killed the reloader's PARENT process -- on Windows, `uvicorn --reload`'s actual worker is a separate `multiprocessing.spawn`-ed CHILD process that does NOT die with its parent, so the old worker kept listening on port 8000 (alongside the newly-started one) and kept silently serving the OLD route table, producing a very confusing live "405 Method Not Allowed" on a route that `pytest`'s in-process `TestClient` (which imports the app fresh, not through the orphaned socket) correctly showed as working. Found via `Get-CimInstance Win32_Process` showing the stale PID's `CommandLine` as `spawn_main(parent_pid=<already-dead-pid>, ...)`. Fixed by killing the orphaned child specifically, not just the parent. Worth remembering for next time: after `taskkill`-ing a `--reload` uvicorn process on Windows, check `netstat -ano` for port 8000 actually going fully quiet (not just the one PID you killed) before trusting a restart.

**9.37 — real bug: a course's country-specific percentage admissions table was getting picked up as `min_cgpa_required`, plus a separate, larger data-hygiene bug found investigating it: ~4500 real course entries' academic-requirement text contains literal unrendered HTML markup (2026-10).**
User report: for University of Glasgow, the Fact-check review kept proposing CGPA 58 regardless of which course PDF was scraped. Investigation (real DB queries against the course-entries table, not assumption) found the actual source text: many Glasgow courses' `entry_requirements.academic` field reads `"Showing requirements for Bangladesh... Bachelors degree (4 years) at 63%-68%... We may sometimes accept... at 58%-63%..."` — a percentage from Bangladesh's own grading scale, in a country-specific exceptions table, not a CGPA, and 58 specifically is the LOWER bound of the exception range, not even the standard figure. `metadata_delta.py`'s `EXTRACTION_SYSTEM_PROMPT` had no rule distinguishing this from a genuine stated CGPA, unlike `min_ielts_required`'s existing "not a pre-sessional or department-specific exception" carve-out. Added the equivalent rule for `min_cgpa_required`, explicitly naming the country-table pattern and the "sometimes accept" exception-tier language. Live-verified against the real Gemini API (not just a mocked test) with the user's exact reported text: `min_cgpa_required` now comes back `null` instead of a percentage figure, while genuinely-stated fields (IELTS, tuition fee) still extract correctly. Caveat, stated honestly rather than claimed as fully proven: isolated testing (single-course content, and a synthetic multi-course mix) could not get the literal value "58" to reproduce even against the OLD prompt -- the model already handled each of those smaller cases correctly on its own. The fix directly targets the exact mechanism in the user's own report and is confirmed not to regress correct extraction, but the precise real-world content combination that produced "58" specifically wasn't reproduced standalone; flagged for the user to re-check once deployed.

Second, separate, larger bug found while investigating the course's raw text: `course_pdf.py`'s `_entry_requirements_sentences` interpolates `entry_requirements.academic` directly into the rendered PDF with no HTML handling -- a real DB query found 4526 real course entries (overwhelmingly `source='crm'`, i.e. the CRM sync, not manually typed) whose `academic` field contains literal `<p>`/`<strong style="...">`/`<li>` markup from a rich-text paste, which rendered as garbled literal tags in the generated course PDF and became noise fed into the same delta-check extraction call. This directly contradicts the file's own docstring claim ("the data team types directly into a structured FORM... free-text fields already arrive as clean first-party prose") for this specific CRM-imported subset. Fixed at the rendering layer (`_normalize_casing`, already the shared "clean up messy admin input" choke point for this exact field): strips HTML tags and un-escapes entities before casing/templating, so a PDF is always rendered clean regardless of source -- no backfill/migration needed since `course_pdf.py`'s own design already renders fresh from the DB on every single download/push, never caching. Scoped to `academic` only after confirming via direct query that none of the other free-text fields (`country_specific_requirements`, `additional_requirements`, accommodation fields) have this problem.

**9.38 — full-codebase dead-code audit and cleanup (2026-10), three parallel read-only agents then a careful hand-verified removal pass.** Real user request: remove genuinely unused code/files/folders, test thoroughly so cleanup itself couldn't break anything. Audited backend, admin frontend, and repo root/widget/docs separately (each agent read-only, grep-evidenced, confidence-rated) before any deletion — the point being that a "clean up the codebase" request is exactly the kind of wide-blast-radius action that needs evidence before action, not a guess-and-delete pass.

Removed, all HIGH confidence (a live caller would have shown up in the grep evidence, and the full suite + a live Postgres smoke run both confirmed nothing broke):
- The orphaned course-entries download surface, already flagged as "deliberately left in place, unused but harmless" in §9.34 above, now genuinely dead end-to-end: `download_course_pdf`/`download_courses_zip`/`set_downloaded` routes (`course_entries.py` API layer) and their backing service functions (`course_pdf.render_courses_zip`/`build_course_zip_filename`/`TooManyCoursesForZipError`, `course_entries_service.set_downloaded`/`CoursePdfSummary`/`mark_courses_downloaded_bulk`), plus the now-pointless `course_pdf_downloaded` field on the `/course-entries` picker response (the DB column itself stays — migrations are never edited/deleted — only the dead read/write/expose code around it is gone). Caught one real gap the agents' grep missed: `test_course_entries_smoke.py` had a second, separate call to the now-removed `render_courses_zip` at line 134 that only surfaced by actually running the real-Postgres smoke suite, not from static grep — exactly the kind of thing "must test, not just believe the audit" catches.
- Two small genuinely-unused leftovers from earlier this session's own work: `admin_users.CannotDeleteSelfError` (defined when building the delete-account feature, never actually raised — the self-delete check ended up living in the route instead) and `pdf_sources.get_active_pdf` (defined, zero callers).
- Two dead CSS custom properties in `globals.css` (`--color-status-green-line`, `--color-status-amber-line`) — leftover scaffolding from the status-pill triad, never referenced as a Tailwind class.
- A stray empty `nginx.conf;C\` directory at the repo root — filesystem debris from a malformed shell command at some point, never git-tracked, zero references.
- `.claude/` added to the shared root `.gitignore` (it was previously excluded only via this machine's local `.git/info/exclude`, which never leaves this machine — a real risk given this repo's own auto-commit policy literally runs `git add -A`).

Explicitly NOT removed, flagged instead for a human/owner decision rather than auto-deleted: `backend/scripts/migrate_pinecone_to_dev_account.py` (a one-off Pinecone account-cutover script, likely finished its job, but account-migration tooling felt like the account owner's call, not a code-cleanliness one); `docs/ui-manual-edits-log.md` (an orphaned-but-real one-time audit snapshot, worth archiving/linking rather than deleting); a few `docs/*.docx` stakeholder reports and `docs/database-er-diagram-full.html` (all actively maintained or plausibly still-current, outside CLAUDE.md's docs index only because they're external/binary deliverables, not because they're stale). Migration files were explicitly out of scope for deletion regardless of findings (append-only historical record, verified structurally clean — single head, no orphaned revisions — not touched).

Verification: full default suite (1331 tests) green, the full `-m smoke` suite (real Postgres) green, admin frontend `tsc --noEmit` clean, `ruff`/`black` clean on every touched file.

**9.39 — real production bug: alumni ZIP upload failing with a 504, root-caused to nginx's default 60s `proxy_read_timeout` (2026-10).**
User report while bulk-uploading real alumni ZIPs: "ZIP upload failed, 504." `/alumni/bulk-upload-zip` runs its whole OCR (Tesseract) + PII-redaction + LLM-extraction pipeline synchronously inside one request/response (no Celery queue for this endpoint) — up to 30 files a zip (`MAX_FILES_PER_ZIP`), each potentially needing OCR plus one or more rate-limited Gemini calls, easily exceeding a minute for anything but a small batch. `nginx.conf` had no `proxy_read_timeout`/`proxy_send_timeout`/`proxy_connect_timeout` directives at all on either the API or admin-panel server blocks, so nginx was using its default 60s read timeout and cutting the connection with a 504 while the backend was still genuinely working, not stuck. Fixed by setting a generous 600s (10 min) read/send timeout and 300s connect timeout on both server blocks (the admin panel's own upload UI proxies through its own block before ever reaching the backend, so both needed the fix, not just the API one). Also bumped `client_max_body_size` 30M → 50M on both blocks while in there — the real binding limit is `MAX_ZIP_BYTES` (40MB, `alumni_intake.py`), bigger than the single-PDF 25MB case that 30M was originally sized for; a zip between 30-40MB would have been silently 413'd by nginx before ever reaching the backend's own, more generous limit.

Live-verified with a real reproduction, not just reading the default-timeout docs: stood up nginx with the real config on a throwaway Docker network against a stand-in backend that sleeps 90 seconds before responding (longer than the old 60s default, inside the new 600s one) — confirmed a real 200 instead of a 504 at the 90s mark. `nginx -t` syntax-checked clean before and after. Caught (again) the same Git-Bash/MSYS path-mangling gotcha noted elsewhere in this doc: an unguarded `docker run -v "$(pwd)/nginx.conf:/etc/nginx/..."` from this shell silently mangles the mount's destination path into a Windows-style one, which is the real, now-confirmed root cause of the stray `nginx.conf;C` directory found and deleted in §9.38's cleanup pass — it was never one-off debris, it's what this exact kind of command produces every time without `MSYS_NO_PATHCONV=1`. Worth remembering: always set that env var before a `docker run -v` with a Unix-style destination path from this shell.

**9.40 — the §9.39 nginx fix didn't actually fix anything: a second, real deploy-process bug meant the new config never reloaded, plus two more real hang-risks found while re-investigating (2026-10).**
User report: "ZIP upload failed, 504" persisted even on a tiny 6MB zip, after §9.39's nginx timeout fix was already pushed. Root-caused `nginx/Dockerfile`'s own comment: `nginx.conf` is bind-mounted, not baked into the image, specifically so it can change independently of a rebuild. That cuts both ways — Docker Compose only recreates/restarts a container when its *image* changes; a `nginx.conf`-only edit produces the same image digest (the widget-build stage, the only thing in that Dockerfile, didn't change), so `docker compose up -d --build` in `.github/workflows/deploy.yml` silently did NOT restart nginx, and the live process kept serving whatever config it loaded at its own last start — meaning the real fix was sitting on disk the whole time, never actually live. Fixed by adding an explicit `docker compose ... restart nginx` as its own step after `up -d --build`, every deploy, unconditionally — cheap (sub-second) and removes the need to remember this quirk for any future `nginx.conf` change.

While re-investigating with a fresh pass (given "still fails even on a small file" didn't fit "legitimately slow processing" as cleanly as a pure volume/size explanation), found two more real, independent hang risks in the same synchronous `/alumni/bulk-upload-zip` request path, both fixed in the same pass:
- `ocr.py`'s `pytesseract.image_to_string` call had no timeout at all — a malformed or unusually dense scanned page could hang the underlying tesseract subprocess indefinitely, with nothing above it (this request has no app-level deadline anywhere) to cut it short. Added a 60s per-page timeout; a timeout now surfaces as a clear `OcrError`, not a hang.
- `llm.py`'s `RetryingStructuredLLM` (4 attempts with backoff) wraps `RotatingStructuredLLM` (every configured key tried once) for multi-key deployments — a genuinely *stalled* (not fast-rejected) call compounds to `4 × N_KEYS × LLM_CALL_TIMEOUT_SECONDS`, which for 5 keys is ~30 minutes for one logical `generate_structured()` call, still with no app-level deadline above it. Added `TOTAL_CALL_DEADLINE_SECONDS = 180.0` as an outer `asyncio.wait_for` ceiling around the whole retry+rotation attempt — deliberately an outer cap only, not a retuning of the existing backoff/rotation values themselves (each already real, incident-driven tuning from earlier sessions).

Verified: new tests for both (a real-tesseract-gated timeout test in `test_ocr.py`, a monkeypatched-deadline test in `test_llm.py` using a genuinely-hanging fake, not just a fast-rejecting one) plus the full default suite and the full `-m smoke` suite (real Postgres, real Tesseract where installed) both green. `deploy.yml` YAML-validated after the edit.

**9.41 — structural fix for the §9.39/§9.40 504 saga: `/alumni/bulk-upload-zip` moved off the request/response cycle entirely, onto Celery (2026-10).**
Even after §9.40's nginx-restart and hang-timeout fixes, the underlying shape of the problem remained: a real multi-document zip's OCR+redaction+LLM work can legitimately take longer than any reverse proxy in front of this backend is configured to wait, and a 504 shown to the admin didn't mean the request failed — the user's own screenshot proved a batch could finish and land successfully in Postgres while the browser still showed an error, because the backend kept working after nginx had already given up and cut the connection. No proxy-timeout value is actually safe against this class of bug; the fix needed to be "don't hold a request open for unbounded background work," not "guess a bigger number."

`POST /alumni/bulk-upload-zip` now does only two fast things before returning `202`: writes a status key via the existing `app/services/upload_status.py` Redis mechanism (previously used only for "did my request finish while the tab was reloaded," now repurposed as the primary status channel), and stages the raw zip bytes to a temp file on the shared `pdf_storage_prod_v2` Docker volume already mounted on both `backend` and `celery-worker` (`alumni_intake.stage_temp_zip`) — then hands off to a new Celery task, `process_alumni_zip_upload` (`app/worker.py`, same fresh-engine/fresh-redis-per-task shape as the existing `scrape_university`/`cutover_university`/`purge_university` tasks). The task reads the temp file back, deletes it immediately (it's real, unredacted student PII — never meant to outlive the one task run that consumes it), then runs the exact same unchanged `bulk_upload_zip()` pipeline the synchronous route used to call directly, reporting `done`/`failed` through the same Redis key. `attempt_id` changed from optional to required on the route, since it's now the only handle the caller has to the eventual real result — there's no longer a synchronous response body carrying it. Frontend (`alumni/page.tsx`) now shows a "Processing N ZIP(s) in the background…" message immediately and polls the existing upload-status endpoint (`uploadStatus.ts`'s new `watchUploadUntilSettled`, a ~10-minute bounded wrapper around the pre-existing `resumeUploadStatus`) instead of blocking on the POST itself. No distributed lock needed on the new task (same reasoning as `send_match_report`'s own docstring) — a duplicate batch on a rare retry is the same accepted, pre-existing risk `upload_status.py` already documented, not a new one.

Live-verified end-to-end against the real stack, not just unit/smoke tests: a real browser session uploading a real zip through the real admin UI, hitting the real backend, real Celery worker, real Postgres, real Redis, and a real Gemini call — confirmed the "processing in background" message appeared in ~4 seconds (previously: however long the full pipeline took, blocking, with nginx free to cut it off partway through), and the batch genuinely landed in "Awaiting review" roughly 35 seconds later with real extracted data. This specific failure mode (a long-held-open connection racing a proxy timeout) is now structurally impossible regardless of any proxy's configured timeout, since the client never holds a connection open for the slow work in the first place.

Also rediscovered in passing while writing the new route-level test for the staging-failure path: `fastapi.testclient.TestClient` re-raises unhandled exceptions to the test by default instead of converting them to a real 500 response — needs `raise_server_exceptions=False` to assert against an actual status code, same gotcha already on record at `test_admin_actions.py`/`test_cutover.py`/`test_universities.py`.

Verified: full default suite (1325 tests) green, full `-m smoke` suite (60 tests, including a new real-Postgres/real-Redis round-trip test for the worker task itself) green, `black`/`ruff` clean on every touched file, admin `tsc --noEmit` clean.

**9.42 — MongoDB removed from the stack (2026-10): provisioned for "Sprint 9 session logging" that was never actually built, confirmed zero real usage.**
A DevOps review flagged the production container count as excessive. Auditing `docker-compose.prod.yml`'s 7 services before cutting anything, one stood out: MongoDB was wired into `app/core/clients.py` and given a `/health` check (`check_mongo`), but a full-codebase grep turned up no `insert_one`/`insert_many`/any write call anywhere — the only thing ever touching it was the health check's own `ping()`. `app/services/widget.py`/`widget_schema.py` carried comments referencing it as backing for "Sprint 9's Mongo session logging," a feature that was apparently scoped but never implemented. CLAUDE.md's "MongoDB (logs only)" line was accurate to the intent, not the reality — it was dead weight from day one of being wired in, never from a later regression. Decision: remove it now: product owner's call, 2026-10 ("mongodb ekhon lagbe na, remove kore dao, dorkar hole dekha jabe" — not needed now, remove it, revisit if it's ever actually needed).

Removed everywhere it was referenced: the `mongo` service + `mongodata`/`mongodata_prod` volumes from both compose files (and `mongo` from `backend`'s/`celery-worker`'s `depends_on`); `AsyncMongoClient`/`mongo_url`/`mongo_db` from `app/core/clients.py`/`app/core/config.py`; `check_mongo` from `app/services/health.py` and its slot in `/health`'s response from `app/api/routes/health.py`; the `pymongo` dependency from `pyproject.toml` (and uninstalled from the venv); `MONGO_URL`/`MONGO_DB` from every env file (`.env.example`, `.env.prod.example`, and the real gitignored `backend/.env`/`.env.prod`); and every doc mention (`CLAUDE.md`, `docs/architecture.md`, `docs/folder-structure.md`, `docs/local-dev.md`, `DEPLOY.md`) describing Postgres/Redis/Mongo as the data-store trio -- now just Postgres/Redis. The two widget-service comments warning whoever eventually builds session logging that raw PII "would land in Mongo verbatim" were reworded to not assert a currently-wired store, without deleting the underlying warning (still relevant whenever that feature actually gets built, on whatever store it ends up using).

Caught a real, unrelated environment issue while re-verifying: the full suite's first post-removal run came back with 203 failures/23 errors, which looked at first glance like the removal had broken something — turned out Docker Desktop had crashed mid-run (a known recurring gotcha in this environment), killing Postgres/Redis out from under the suite. Confirmed via `docker ps` genuinely failing to reach the daemon, not just a slow response. Restarted Docker Desktop, brought `postgres`/`redis` back up clean (`--remove-orphans` cleared the now-undefined `mongo` container Compose flagged on its own), and reran: full suite 1325 passed, smoke suite 60 passed, both clean. A fresh `uvicorn` boot plus a live `GET /health` call confirmed the real response shape too: `{"postgres", "redis", "pinecone"}`, no `mongodb` key, `status: "ok"`. Worth remembering: an unexplained mass test failure right after an unrelated infra change is worth checking Docker's own daemon state before assuming the change caused it.

**9.43 — real bug: an admin started password-protecting alumni documents before upload (for transfer safety), which the pipeline couldn't read at all, at two independent, separately-discovered layers (2026-10).**
User question: "I've started password-protecting the files in my alumni ZIP uploads — will this still work?" Answer at the time of asking: no. Verified directly with a real encrypted PDF (`pypdf.PdfWriter.encrypt`) that the existing pipeline raised `PdfExtractionError: could not extract text from PDF: File has not been decrypted` — every protected document would land in the "extraction failed, enter manually" fallback, defeating automated extraction for the whole batch.

While building the fix (a shared, optional `password` field, confirmed via the product owner's answer: one password per upload, tried against whatever's actually protected, not per-file), a **second, independent, more severe real failure** surfaced from the live Celery worker log during unrelated testing: a real user's zip upload (`abisoyesalvador1@gmail.com_*.pdf/.docx/.jpg`) failed outright with `is encrypted, password required for extraction` on every single entry — the admin's zip tool was AES-encrypting the **whole archive**, not (or not only) individual documents inside it. `ZipInfo.compress_type=99` in the real log is WinZip's AE-x marker — confirmed via a live `pyzipper` reproduction that the stdlib `zipfile` module cannot decrypt AES-encrypted zip entries **at all**, with any password, unlike the legacy ZipCrypto it does support; only `pyzipper` (new dependency) can. This was the actual, confirmed-via-production-logs root cause — the originally-assumed "individual documents are encrypted" theory was real too, but not what was actually breaking in practice.

Fixed at both layers, one shared password tried at each:
- **Document layer** (`app/services/document_text.py`): `extract_pdf_text` (now also takes `filename`/`password`) checks `reader.is_encrypted` and calls `reader.decrypt()`, raising a new `PdfPasswordRequiredError` with a clear wrong-vs-missing-password message (decrypt() returns a falsy `PasswordType` on failure rather than raising — checking the return value matters, not just catching an exception). `extract_docx_text` gained the same shape via a new `msoffcrypto-tool` dependency (OOXML/OLE decryption; python-docx can't open an encrypted package at all) and a matching `DocxPasswordRequiredError`. `.txt` is unaffected — there's no standard, library-recognized password-protection format for plain text, so password has no effect there, stated honestly rather than silently ignored.
- **Archive layer** (`app/services/alumni_intake.py`'s `_extract_zip_entries`): switched from stdlib `zipfile.ZipFile` to `pyzipper.AESZipFile` unconditionally (confirmed via a real round-trip test: it reads a plain unencrypted zip identically to `zipfile`, so this isn't a conditional/encrypted-only path), with `archive.setpassword()` when a password is given. A wrong/missing password on every entry surfaces through the SAME existing `NoReadableZipEntriesError` path already built for "every entry fails to read" (2026-08-16) — no new error-handling shape needed there, just a real password able to actually succeed now.

One shared `password` threaded through the whole call chain: routes (`/alumni/bulk-upload`, `/alumni/bulk-upload-zip`, `/alumni/{batch_id}/documents`, all as an optional `Form` field) → `alumni_intake.bulk_upload`/`bulk_upload_zip`/`add_documents` → `_stage_documents` → `extract_document_text`, and separately into `_extract_zip_entries`'s own `zip_password`. For the ZIP route specifically (async via Celery since the 2026-10 timeout fix, §9.41), the password travels through Celery's Redis broker as a plain task argument for the few seconds until the worker picks it up — never logged, never persisted, same transient-exposure window the zip's own raw bytes already get via the temp-file handoff. Frontend: one optional password `<input type="password">` on the alumni page (not per-file, not per-upload-click — session-only state reused across uploads), wired into both the ZIP dropzone and the "Add files" action.

A real `isinstance` bug was caught and fixed while building this: `pyzipper.AESZipInfo` does **not** inherit from stdlib `zipfile.ZipInfo` (pyzipper vendors its own complete fork) — an `isinstance(x, zipfile.ZipInfo)` check in a test helper silently always took the wrong branch, passing a ZipInfo *object* to `getinfo()` instead of a filename string, producing a confusing `KeyError` that had nothing to do with the actual password logic being tested. Worth remembering for any future pyzipper work: check against `pyzipper.ZipInfo`, not `zipfile.ZipInfo`.

Verified live, end-to-end, against the real stack — not just unit tests: built a real AES-encrypted zip (`pyzipper`) containing a real independently-password-protected PDF (`pypdf`) inside it, same shape as the real user's report, uploaded through the real admin UI. Wrong password: real, specific failure (`"...every file in this zip failed to read -- certificate.pdf: Bad password for file 'certificate.pdf'"`), not a hang or a silent wrong success. Right password: real batch landed with real extracted data (`alumni_cgpa: 3.6`, major correctly parsed), both the archive layer and the document layer unlocked by the one shared password. Full default suite (1339, up from 1325 — new real round-trip tests for both layers plus a mocked-at-the-module-boundary DOCX password test, since no pure-Python *encryption* library exists to build a genuine encrypted-DOCX fixture here) and the `-m smoke` suite (60) both green; `black`/`ruff` clean; admin `tsc --noEmit` clean.

**9.44 — self-inflicted production outage: §9.43's commit crashed the whole backend on boot, because `pyzipper` was never actually added to `pyproject.toml` (2026-10).**
User report: production login stopped working, and scraping "became slow again" shortly after. `import pyzipper` was added at module scope in `app/services/alumni_intake.py` as part of §9.43's zip-archive-password fix, but the package itself was only ever `pip install`ed directly into the local dev venv during testing — never added to `pyproject.toml`'s `dependencies` list. Every local test run passed because that venv already had it; a genuinely fresh install (the real production Docker image, which `docker-compose.prod.yml`'s `backend` AND `celery-worker` services both build from) does not. Since the deploy workflow (`.github/workflows/deploy.yml`) runs on every push to `main`, §9.43's commit auto-deployed and auto-broke production within minutes of being pushed.

Root-caused and verified directly, not guessed: built the real `backend/Dockerfile` image locally and ran `python -c "import app.main"` inside it — reproduced `ModuleNotFoundError: No module named 'pyzipper'` raised from `app/main.py`'s own router-import chain (`main.py` → `routes/alumni.py` → `services/alumni_intake.py`), which means uvicorn's own process fails before it can bind to a port at all — the entire backend was down, not degraded. `celery-worker` builds from the exact same image, so it was down too, which fully explains both symptoms as ONE outage rather than two unrelated problems: login failed because the API was unreachable, and scraping looked "slow" because the worker that processes scrape tasks had been crash-looping, not actually behind on real work.

Fixed by adding `pyzipper` to `pyproject.toml`'s `dependencies` (the actual missing line), then re-verified the exact same way the bug was found: rebuilt the real Docker image, confirmed `import app.main` now succeeds. Also ran `deptry` (already present in this project's own dev dependencies, a tool built specifically to catch this class of bug) across the whole codebase afterward to confirm no second undeclared-dependency landmine was hiding the same way — clean (only pre-existing, unrelated DEP002 false-positives for CLI-entrypoint/driver packages deptry can't see used indirectly).

Pushed immediately as its own commit once confirmed, triggering a fresh auto-deploy. Worth remembering: a package manually `pip install`ed into a dev venv during active feature work is invisible to this exact failure mode until something forces a truly clean install — `deptry` (or an equivalent check) run before pushing, not just a passing local test suite, is the real guard against it; add it to pre-push habits for any commit that introduces a new import.

**9.45 — §9.43's admin-typed password field replaced with one fixed, automatic, CRM-wide password (2026-10).**
Product owner's decision: no admin should ever manually type a password for alumni uploads — CRM-exported documents always use one fixed convention, so the system should just apply it automatically. New setting `ALUMNI_DEFAULT_DOCUMENT_PASSWORD` (`app/core/config.py`); a new `_resolve_password(settings, password)` helper in `alumni_intake.py` is called at the top of `bulk_upload`/`bulk_upload_zip`/`add_documents` — an explicitly given `password` still wins (kept for a genuine one-off override, e.g. a manually-protected document that used a different password), but when none is given, the configured default is tried automatically, exactly the same way an explicit password already was (same decrypt code paths, both layers, unchanged). A blank setting resolves to no password at all, same as before this existed.

Removed the manual `<input type="password">` the admin UI gained in §9.43 — the alumni page's dropzone and "Add files" action no longer send any password at all; the backend default does the work. The route-level `password` form field and the frontend API client's optional `password` parameter were deliberately left in place (not deleted) — they're a real, already-tested override path, just unused by the current UI, not dead code.

Verified: two new tests confirm the real behavior — one with ONLY the configured default set and no caller password, using a real AES-encrypted zip (`pyzipper`) built with that same password, confirming it unlocks with zero password argument from the caller; one confirming an explicit caller password still overrides a (deliberately wrong) configured default. Full suite (1341) + smoke suite (60) green; `deptry` re-run clean (no repeat of §9.44's missing-dependency mistake); admin `tsc --noEmit` clean.

**9.46 — two real bugs found from the same real user zip: a misleading error message, and .jpg/.png images never supported at all (2026-10).**
User pasted a real result from the real `abisoyesalvador1@gmail.com` zip (the same one from §9.44's incident) after both password fixes landed: the zip and its PDFs unlocked correctly now, but several `.jpg` files (Bachelor Certificate, Passport, Transcript) still failed. The Review modal's banner told the admin "the file may be corrupted or password-protected" — but the real, already-correct backend error was simply `UnsupportedDocumentError`: this pipeline only ever accepted `.pdf`/`.txt`/`.docx`, and never attempted to explain THAT specific reason in the banner, which hardcoded one guessed cause for every failure regardless of what actually happened.

Fixed the message first (`frontend/admin/src/components/alumni/ReviewModal.tsx`): the banner now lists each failed document with its own real `extraction_error` text (already on the API response, just never surfaced in the banner itself) instead of a single guessed sentence. Live-verified: uploaded a real mixed zip (one real PDF, one `.jpg`) through the real UI, confirmed the modal now shows the real reason, not the old misleading one.

Second, bigger gap: `.jpg`/`.png` genuinely had **never** been supported, independent of anything from this session — a real, recurring pattern in actual CRM exports (passport/certificate photos uploaded directly, not wrapped in a PDF), not a one-off. Confirmed with the user before building (a real feature decision, not just a bug fix) — decision: add real OCR support, reusing the Tesseract infrastructure already built for scanned PDFs (`app/services/ocr.py`) rather than building a second OCR path.

`TesseractPdfOcr` gained `extract_text_from_image(data)` — shares the actual Tesseract call/timeout/error handling with the existing PDF-page path via a new private `_ocr_one_image` helper (factored out of the per-page loop, zero behavior change to the existing PDF path). Unlike a PDF, a raw image has no "extractable text layer" to check first — `document_text.py`'s `extract_document_text` now routes `.jpg`/`.jpeg`/`.png` straight to OCR unconditionally, the same `OcrNotConfiguredError` as the PDF path when OCR is disabled, no password handling (images aren't a container format with their own encryption feature, same reasoning already applied to `.txt`). `UnsupportedDocumentError`'s own message updated to name the now-larger supported set.

Verified: new unit tests (`test_ocr.py`, `test_alumni_extraction.py`) covering the open-failure/missing-binary/timeout paths, PLUS a real, unmocked round-trip test — a real `.jpg` built with `PIL.ImageDraw`, run through the actual installed Tesseract binary, confirmed real text extracted. One pre-existing test (`test_bulk_upload_stages_unsupported_files_instead_of_rejecting`) used `.jpg` as its "still obviously unsupported" example and needed updating to `.mp4`, now that `.jpg` is a real, supported case. Live end-to-end, not just tests: a real `.jpg` with real drawn text ("Bachelor of Science in Computer Science", "CGPA: 3.75", "Bangladesh"), uploaded through the real `/alumni/bulk-upload-zip` route, real Tesseract OCR, real Gemini extraction — landed with `extraction_error: None`, `alumni_cgpa: 3.75`, `alumni_nationality: 'Bangladesh'`, major correctly parsed as Computer Science.

Also re-learned the §9.44 lesson the hard way while verifying live: the first live attempt hit a genuinely stale backend process (two stray `uvicorn`/`celery` processes survived from earlier in the session, one even on the wrong system Python interpreter, same duplicate-process pattern `docs/local-dev.md`'s own gotchas section already names) and returned the OLD pre-fix error message despite `--reload` supposedly watching the file. Killed both, restarted genuinely fresh, re-ran the exact same real upload — confirmed working. Worth re-remembering: never trust a long-running `--reload` process after a backend change, verify the PID is actually fresh before trusting a live result.

Full suite (1347, up from 1341) + smoke suite (60) green; `deptry` re-run clean (`pillow` now shows as a genuinely-used dependency instead of the prior false-positive "unused" flag, a nice side-confirmation); `black`/`ruff` clean; admin `tsc --noEmit` clean.

**9.47 — real bug: `LLMOutputError` (Gemini's response failed schema validation) was never retried, even though it's often just as transient as a rate limit (2026-10).**
User report: a real alumni document (`Shab_Noor_Previous_CAS.pdf`, a UK Student Visa CAS confirmation letter) failed extraction with `"gemini returned no parsed DocumentExtraction output"`. Checked the real upload history for this exact file first: it had been uploaded 4 times across 3 separate months, succeeding once and failing the other 3 times with the identical error — a real, recurring pattern for this specific document, not a one-off.

Root-caused by reproducing the real failure directly: queried the real (already-redacted, PII-safe) `redacted_text` for the failed attempt out of `alumni_staging`, and replayed the exact same system prompt/schema against the real Gemini API. The SAME content, replayed moments later, returned a perfectly valid response (`finish_reason: STOP`, clean JSON, passed schema validation) — proving the document's content was never the problem. `RetryingStructuredLLM`'s own docstring had assumed "schema/output failures are not transient and must surface immediately," which this directly disproves for at least this real case: a bare retry (even reusing the SAME API key) resolves it.

Fixed by giving `LLMOutputError` its own short, independent retry budget in `RetryingStructuredLLM` (`OUTPUT_ERROR_MAX_RETRIES = 2`, `OUTPUT_ERROR_RETRY_DELAY_SECONDS = 2.0`) — separate from the rate-limit backoff ladder, since there's no quota window to wait out here, just a couple of quick extra attempts. Deliberately bounded, not unlimited: a genuinely malformed/unparseable response for real content-shape reasons should still fail fast rather than retry forever disguising a real problem. `RotatingStructuredLLM` itself is unchanged (still only advances keys on a rate limit) — the fix at the outer `RetryingStructuredLLM` layer already covers both the single-key and multi-key deployment shapes, and a retry's key choice doesn't affect generation quality, which replaying the SAME key already proved.

Verified: new tests for the retry-then-succeed case, the exhausted-budget-then-raise case, and a mixed-failure-sequence case confirming the rate-limit and output-error retry budgets are tracked independently and don't steal from each other. Then the real case itself, directly: re-ran the exact same real document/prompt through the real `get_structured_llm()` client with the fix in place — succeeded, extracting the same correct fields (`Software Engineering`, `BS`, 2019, Pakistani) confirmed earlier against a working key. Full default suite (1349) green at the time of this change; the smoke suite could not be re-verified as a whole in this same pass — a concurrent, unrelated in-progress change from another active session (`app/worker.py` importing a not-yet-created `app.services.pipeline_agent` module) was mid-edit in the same working tree and broke test collection repo-wide; confirmed via the failure's own traceback that this was that unrelated cause, not anything from this fix, and left every file outside `app/services/llm.py`/`tests/test_llm.py` untouched accordingly.

**9.48 — real production report: "Clean up isn't working" — root-caused to a DIFFERENT, more consequential bug: just 1-2 orphaned staging chunks silently blocked an ENTIRE university's cutover, and neither Clean up nor a re-scrape was the right fix (2026-10).**
User report, with a real production screenshot (University of Edinburgh, `aicounsellor.studyuk.today`): "Live: 0" despite "Staging (awaiting cutover): 638" and "Orphaned (no vector): 2". First verified Purge/"Clean up" itself was NOT broken — enqueued and ran a real purge locally against real Pinecone+Postgres (unrelated small test case), succeeded cleanly end to end. The real cause was in `cutover.py`'s own completeness check: `_COUNT_ORPHANED_STAGING` refuses the ENTIRE cutover — not just the bad rows — if even one `status='staging' AND superseded_at IS NULL` chunk has `pinecone_status='orphaned'` (`"completeness check failed — nothing was flipped"`). 2 broken embeds were blocking all 638 real, valid chunks from ever going live.

Confirmed "Clean up" genuinely CANNOT fix this specific case either: `admin_actions.py`'s `_SELECT_PURGEABLE_CHUNKS` only ever targets `status='flagged'` or already-`superseded` staging rows — a plain, not-yet-superseded staging+orphaned chunk matches neither, by design (the UI's own "Orphaned (no vector)" tile deliberately has no "(awaiting purge)" suffix, unlike Flagged/Superseded). My first suggested remedy — re-scrape the whole university to supersede the bad chunks — was correctly pushed back on by the user: re-scraping ~79+ universities' worth of real content for a 2-chunk problem is real, needless cost.

The actual fix: `retry_chunk_sync` (`app/services/retry_sync.py`, the existing "Retry Pinecone Sync" admin action) already re-embeds a single chunk from its OWN already-stored `raw_chunked_data` — no re-scrape, no re-chunking, no LLM extraction cost, just one embed+upsert call for the one bad row — but was deliberately scoped to `status='scraped'` (live) chunks only, on the explicit prior assumption that "staging/flagged chunks already have a working remedy (re-scrape, or Purge)." This session's own investigation directly disproves that assumption for the not-yet-superseded-staging case: there was no working remedy for it at all. Extended eligibility to also cover `status='staging' AND superseded_at IS NULL` (still rejects already-superseded staging rows and flagged rows — those genuinely do have Purge as their remedy). The one behavioral fork: a live chunk's re-embed must patch Pinecone metadata to `"status": "scraped"` (the existing behavior, since `upsert_chunk_embeddings`'s own default always writes `"staging"`), but a staging chunk's re-embed must NOT apply that patch — `"staging"` is already the correct, real status for that row. Extended the same eligibility to the two read paths that surface this to the admin: `university_detail.py`'s `_SELECT_RETRYABLE_CHUNKS` (the per-university "N needs sync retry" button + list) and `overview.py`'s `retryable_orphaned` count (the Universities list page's "needs sync retry" filter) — the frontend itself needed zero changes, both already render generically off whatever the backend returns.

Verified: extended the real Postgres+Pinecone smoke test (`test_retry_sync_smoke.py`) with two new real cases — a staging+superseded+orphaned chunk still correctly rejected (Purge's job), and a staging+NOT-superseded+orphaned chunk now succeeding with a real embed+upsert, confirming Pinecone's real metadata reads back `"staging"` (not incorrectly patched to `"scraped"`). Could not fix the real Edinburgh chunks directly — that's live production data, unreachable from local dev (confirmed: `uni-fa46dadcdc43` doesn't exist in the local `ai_recom_dev` database at all) — this fix needs to deploy, then the real "N needs sync retry" button on the real Edinburgh page does the rest. Full default suite (1349) green, full `-m smoke` suite green, `black`/`ruff` clean.

**9.49 — built a fully autonomous "pipeline agent" (CRM sync → auto-mapping → AI web research → scrape → cutover → cleanup, zero human checkpoint), shipped it, then the product owner reverted the decision and had it removed entirely (2026-10).**
Built per an explicit, repeatedly-confirmed request: one admin click would run the whole CRM-to-live pipeline for one or more universities with no review at any step, including the two highest-risk stages (AI-sourced missing-field web research autofill, and Publish/cutover) — the user was asked directly whether to keep a human checkpoint on those two specific stages and chose full autonomy both times ("Dutai full-auto — kono manush lagbe na"). Shipped: `app/services/pipeline_agent.py` (orchestrator), `course_field_research.py` (Firecrawl site-restricted search → fetch → Gemini structured extraction, confirmed live-working against a real university domain before building), `university_fuzzy_match.py` (skip-not-guess CRM-mapping fallback), `pipeline_agent_log.py` (4 audit tables, since a zero-checkpoint run has no other way to review what it did), a `pipeline_agent:read`/`:write` Access Control split, and a `/pipeline-agent` admin page with its own university-picker trigger.

After using it, the product owner reversed course: "ami to fully ekta ai agent banate bolechilam je sob korbe" (confusion when told some sub-steps still had pre-existing manual alternatives) resolved into a harder decision once actually tried — remove the autonomous agent entirely, replace it with a narrower, human-reviewed flow: CRM sync still **auto-uploads** new/updated courses for scrape (no separate manual push step), and the admin dashboard surfaces **which universities have courses pending scrape** (a new `courses_pending_scrape` count/filter, reusing the existing `updated_at > pushed_at` query `list_entries_needing_scrape_push` already had), but a human on the data team still reviews and triggers the actual scrape/cutover themselves — no AI web research, no auto-mapping, no auto-publish, no auto-cleanup.

Removal was a genuine forward migration, not a file deletion — `f1a9c3d7e825`/`b2e74f1a9c06` had already reached the shared dev DB and production (the feature had been pushed and auto-deployed), so a new migration (`c9a4e2f7b315`) drops the 4 audit tables, the 2 permission-key grants, and the 2 now-agent-only columns (`official_website_url`, `consecutive_missed_syncs`) forward from that real state, rather than editing already-applied migration files. `list_entries_needing_scrape_push` and the manual "push to scrape" route's orchestration logic were the two pieces worth keeping — the latter extracted into a new shared `course_entry_scrape_push.py` (previously only lived inline in the route handler) so both the route and the new CRM-sync auto-upload hook call the identical sequence instead of duplicating it.

Verified: full suite (1358, down from 1375 — the removed agent-only tests) + smoke suite (63) green against a real resynced local DB (had to manually drop stray leftover agent tables/columns first — the local dev DB had drifted out of sync with its own tracked alembic version during the build-then-revert cycle); migration upgrade/downgrade/upgrade round-trip confirmed clean, ending at a single head; `deptry` clean (no dependency left orphaned); admin `tsc --noEmit` clean after clearing a stale `.next/types` cache that still referenced the deleted pages. Worth remembering for next time: build the narrower, human-reviewed version first and only add autonomy on top once asked for by someone who has actually used the narrower version — this session built the riskier, harder-to-reverse version first on an explicit request, and still ended up reverting most of it once it existed as something real to react to.

**9.50 — removed the Sprint 9 Excel bootstrap-import pipeline's code entirely, at the product owner's request (2026-10).**
This was always a one-time job (`app/services/excel_import.py` + `app/services/xlsx_reader.py` + the `scripts/import_excel_universities.py` CLI entrypoint), not a recurring feature — it seeded ~275 universities from a Data-team Excel rollup back in Sprint 9 and was never meant to run again. With that job long done, the product owner asked for the import code itself to be removed. Deleted: the two service modules, the CLI script, and their two test files (`test_excel_import.py`, `test_import_excel_universities.py`).

Deliberately kept, as a separate concern: `app/services/excel_removal.py` (the admin's "Remove Excel data" action), the `data_source='excel_import'` / `source_type='excel'` column values themselves, and the `_vector_metadata` three-way branch in `scraping.py`. None of that is import-pipeline code — it's how the system represents and lets staff clean up universities/chunks the old pipeline already created, and that legacy content is explicitly allowed to coexist with real scraped data indefinitely (§ design decision in `excel_removal.py`'s own docstring). Removing the *creation* path doesn't require touching how already-created rows are displayed, matched, or manually retired.

Updated `docs/architecture.md` §4 (Excel import dropped from the list of currently-active ingestion paths, with a note pointing here) and `docs/folder-structure.md` (both deleted files removed from their listings). No schema change — `data_source`/`source_type` keep the `excel_import`/`excel` values for existing rows.

**9.51 — real production incident: Pinecone's hosted embedding model hit its org-wide monthly token quota, breaking student search entirely — fixed by moving embedding off Pinecone onto Gemini directly (2026-10).**
Surfaced first as a `429 RESOURCE_EXHAUSTED` on an admin "Retry sync" action for 3 orphaned university chunks, with Pinecone's own error message naming the real cause: `multilingual-e5-large`'s free 5,000,000-token/month embedding-inference quota, exhausted for the whole Pinecone organization. Investigating the blast radius found this wasn't limited to those 3 chunks at all — `matching_retrieval.py`'s `_embed_query_sync` (now `_embed_query`) calls this exact same hosted model on **every single student search**, confirmed live: a profile that had produced a perfect result earlier the same session now returned a bare `HTTP 500` from production.

Also explained a second real discrepancy the product owner caught while reviewing this: the alumni Pinecone index held only 8 vectors despite 30+ `alumni_profiles` rows existing. Not a bug — `map_outcome` (`alumni.py`) already correctly marks a row `pinecone_status='orphaned'` on embed failure, but `retry_sync.py`'s own per-row "Retry sync" action only ever fixes one orphaned row at a time, on request, and was hitting this exact same quota wall on every attempt — the backlog just grew, unresolved, admin click by admin click.

Considered and rejected before landing on the real fix: (1) upgrading Pinecone's plan — ruled out by the product owner (cost); (2) waiting for the monthly quota reset — leaves the whole student-facing widget down for an unacceptable stretch; (3) self-hosting the embedding model in-process (`sentence-transformers` + the public `intfloat/multilingual-e5-large` weights) — would have worked (same model, same vector space, zero ongoing vendor quota) but was rejected by the product owner specifically for adding a new, heavier dependency (~2GB of model weights + `torch`) to the production image; (4) a second, fresh Pinecone account/project just for its own untouched quota — rejected as not a real fix, since the product owner explicitly wanted something that wouldn't recur, and a second account is still a finite quota under someone else's billing, just a bigger number.

Landed on: embed via **Gemini** (`gemini-embedding-001`) directly, using the exact same `GEMINI_API_KEY`/`GEMINI_API_KEYS_ADDITIONAL` rotation every other Gemini call in this codebase already uses — no new dependency, no new vendor account, and (real-tested live) `output_dimensionality=1024` matches the existing Pinecone indexes' dimension exactly, so every already-created index keeps its current id/vector shape; only the embedding *source* changes. New `app/services/gemini_embed.py` mirrors `llm.py`'s `GeminiStructuredLLM`/`RetryingStructuredLLM`/`RotatingStructuredLLM` shape (same backoff ladder, same per-key sliding-window pacing) for the embedding endpoint specifically. All 4 real embed call sites (`matching_retrieval.py`, `alumni_story.py`, `approved_corpus.py`, `scraping.py`) moved onto it.

Because old (e5) and new (Gemini) vectors are NOT the same semantic space — comparing a Gemini-embedded query against an e5-embedded document would silently produce meaningless similarity scores, not just slightly-worse ones — this also required a one-time migration of every already-stored vector, not just a go-forward fix. New `app/services/embedding_migration.py` (triggered from a new admin-panel button, Settings → Maintenance, `POST /embedding-migration/run`, enqueue+poll same as Scrape/Cutover/Purge) re-embeds and re-upserts **every** row in `university_chunks` (~1,558 real rows), `alumni_profiles` (~8, soon to be 30+), and `approved_recommendations` (~48) at the time this was built — deliberately not scoped to `pinecone_status='orphaned'` rows only, closing the whole backlog described above in one pass. University-chunk metadata is rebuilt from each row's real current `status` column (never hardcoded `"staging"`, unlike `scraping.py`'s own `_vector_metadata`, which is only ever correct at initial-scrape-upsert time). Approved-corpus text is rebuilt via the same `student_submissions` join `sync_approved_recommendation` uses at write time, since `approved_recommendations` itself never stores `desired_degree_level`/`desired_course`/`preferred_countries`.

Full suite (1362, incl. 4 new tests) green; `black`/`ruff` clean; admin `tsc --noEmit` clean. No schema change — this is a vendor/pipeline swap, not a data-shape change.

**9.52 — two real follow-up bugs found live, same day, running §9.51's own migration in production: no visibility into a long-running task, and a scope bug that would have burned ~20,000 needless Gemini calls.**
First run: the admin UI hit its 10-minute poll ceiling with zero indication of whether the task had actually died or was just slow, and the product owner separately asked a fair question — "if I run this again, does it redo work it already finished?" (yes, by the original design, since every run reprocesses everything unconditionally). Fixed the visibility gap: `run_embedding_migration_task` now reports real per-stage progress via Celery's own `update_state(state="PROGRESS", ...)`, surfaced through `GET /tasks/{id}`'s new `progress` field and rendered as a live bar on the Maintenance page; the task also now logs its own completion/failure to the Activity log (attributed to the triggering admin), not just "started" from the enqueue route — the original version had no durable record of a run that finished (or failed) after the browser stopped polling.

Re-running after that fix surfaced a real, more serious bug: the progress bar showed `university_chunks 1600/21623` — compared at the time against ~1,558, a number that turned out to be wrong (see §9.53 below for the correction). `_SELECT_ALL_CHUNKS` was unconditional ("every row," by design, matching alumni_profiles/approved_recommendations) but `university_chunks` is not a small table shaped like those two — it accumulates **every** chunk ever created across every scrape/cutover cycle, including flagged content (CLAUDE.md: "remove" = flag, never a hard delete) and staging chunks already superseded by a later scrape, both of which are retired content awaiting Purge and were never meant to have a live Pinecone vector at all. `retry_sync.py`'s own `retry_chunk_sync` already excludes exactly this (its docstring: flagged/superseded rows "already have a working remedy (Purge, since they're retired content either way)") — `_SELECT_ALL_CHUNKS` just hadn't been given the same filter. Fixed by adding the identical eligibility condition retry_sync.py already uses: `status = 'scraped' OR (status = 'staging' AND superseded_at IS NULL)`. The in-flight production run from before this fix was left to finish on the old, unconditional logic rather than killed — wasteful (re-embedding content that didn't need it) but not incorrect, and there was no task-cancel endpoint built to stop it cleanly anyway.

**9.53 — three more real fixes from the same live production run: a wrong root-cause number, a token-waste concern on re-runs, and a genuine hang risk.**
First, a correction: §9.52's "~1,558 real Pinecone vectors" was measured by calling `describe_index_stats()` against the LOCAL backend's own `.env` credentials -- which point at the **dev** Pinecone account (a snapshot copied from production back on 2026-08-01, per that `.env`'s own comment, and never kept in sync since -- `.env.prod.example`'s comment confirms prod is "a separate Pinecone project from dev"). The real production run kept showing `university_chunks ... /21533` even after §9.52's flagged/superseded filter landed, because 21,533 is legitimately close to the real, current, much-larger production total -- not a bug. The flagged/superseded filter itself is still correct and worth keeping, it just was never the explanation for a "~20,000-row gap" that was comparing two different Pinecone accounts to begin with.

Second, the product owner raised a fair, real concern live: re-running this migration re-embedded everything again, including rows a previous run had already finished -- real Gemini cost for no benefit. `pinecone_status='synced'` alone can't distinguish "already migrated to Gemini" from "still on the old Pinecone e5 vectors," since both read the same. New `embedding_model` column (migration `ce1643bda2e4`, defaults to `'pinecone-e5'` for every existing row, set to `'gemini'` only by this migration's own successful UPDATEs) tracks which model actually produced the live vector. `run_embedding_migration`/the Celery task/the route all gained a `force` parameter (default `False`): a plain re-run now only processes rows not yet confirmed on Gemini (new, failed, or still e5) -- an `'orphaned'` row is always retried regardless of `embedding_model`, since orphaned means no working vector exists at all. `force=true` (a new checkbox on the Maintenance page) is the explicit opt-in to reprocess everything anyway. Same session: a page refresh mid-run reset all component state, making an actually-still-running migration silently look idle with no progress bar -- fixed by having the Redis SET-NX lock store the real task_id as its value (not a bare `"1"`) and adding `GET /embedding-migration/current`, which the Maintenance page now checks on mount to resume polling automatically.

Third, and most serious: a live run's progress genuinely stalled on one batch for a long time with no error and no further movement. Root cause: `GeminiEmbedder`/`RetryingEmbedder` (`gemini_embed.py`) already bound the embed call itself (client timeout + a capped retry ladder), but the per-batch Pinecone `upsert` call had no timeout anywhere in this module -- a hung network call there could block the whole migration indefinitely with nothing to catch it. Fixed by wrapping each batch's full body (embed + upsert + mark-synced) in `asyncio.wait_for(..., timeout=BATCH_DEADLINE_SECONDS)` (120s) -- a timeout now surfaces as a normal, recorded batch failure via the existing per-batch `try/except`, and the loop always keeps moving to the next batch instead of stalling forever. Verified with a real test that makes a batch hang for a (mocked) hour and confirms the migration still finishes, recording exactly one batch error.

Full suite (1373) green; `black`/`ruff` clean; admin `tsc --noEmit` clean.

**9.54 — the real throughput bug behind §9.53's "stalled progress" report: every batch was going through the SAME single Gemini key for the entire run, never touching the other 11 (2026-10).**
§9.53's `BATCH_DEADLINE_SECONDS` fix stopped the migration from stalling *forever* on one batch, but a fresh production run was still only covering ~192 rows in 10 minutes against a real total in the tens of thousands -- clearly not "fixed," just no-longer-infinite. Root-caused the real reason: `run_embedding_migration` called `get_embedder(settings)` once and processed every batch sequentially through that ONE `RotatingEmbedder` -- which is STICKY by design (`gemini_embed.py`'s own docstring already explained this for the single-search/single-scrape case it was built for): it only moves off its current key on a REAL rate-limit error from Google, and this project's own in-process pacing (`GEMINI_CALLS_PER_MINUTE=14`) is deliberately tuned to stay under Google's real per-key limit specifically so that error -- and therefore a rotation -- almost never fires. For one search or one scrape's chunk-tagging batch, that's correct and intended. For ~600+ sequential migration batches, it meant every single one waited on the SAME key's ~14-calls/min budget for the whole run, never using the other 11 real keys at all -- capping real throughput at roughly 1/12th of what 12 keys should give, which fully explains the apparent "stall."

Fixed with a genuinely different concurrency model for this one caller: new `get_embedder_pool(settings)` (`gemini_embed.py`) returns N independent adapters, one per real key, each with its own rate limiter (instead of one shared, sticky rotator). `embedding_migration.py`'s new `_run_batches_concurrently` helper round-robin ASSIGNS each batch to `pool[index % len(pool)]` up front and runs all batches concurrently via `asyncio.gather` bounded by `asyncio.Semaphore(len(pool))` -- the same shape `scraping.py`'s own chunk-tagging concurrency already uses, just with per-batch key assignment added. `get_embedder` itself (used by every other real call site -- search, scraping, alumni, approved-corpus) is untouched; this is scoped to the migration's own bulk use case, where sequential-with-sticky-rotation was the actual mismatch. Verified with a real test asserting 6 batches across a 3-embedder pool split exactly 2/2/2.

Full suite (1376) green; `black`/`ruff` clean.

**9.55 — real, more severe follow-up to §9.54: a run got genuinely wedged, permanently starving the single (`--pool=solo`) Celery worker for 2+ hours with no error and no way to recover without server access.**
The Activity log made this undeniable: **5** "Embedding migration started" entries across one day, **zero** "finished" or "failed" entries. `--pool=solo` means exactly one task runs at a time -- the first (11:35am) run got wedged somewhere (most likely still inside the window before §9.53/§9.54 landed, so without BATCH_DEADLINE_SECONDS or the key-rotation fix yet), and every subsequent "Run" click the admin made just queued silently behind it, each correctly logging "started" (that happens at enqueue time) but never getting a turn to actually execute -- indistinguishable, from the admin panel alone, from "broken." With no SSH, no Dokploy dashboard, and no provider panel access, the admin's only lever had been asking for a redeploy each time (which happens to restart the worker container, incidentally un-wedging things) -- clearly not sustainable.

Three real gaps, fixed together:
1. **No way to force-clear a stuck state from the admin panel.** New `POST /embedding-migration/cancel`: clears the Redis running-lock immediately (so a fresh run is never blocked) and asks Celery to revoke/terminate the stuck task as a best effort. New "Cancel / Force-stop" button on the Maintenance page, shown while a run is in progress or timed out.
2. **No guarantee the worker itself could ever recover on its own**, even with (1) available -- revoke can't always interrupt a genuinely wedged task's Python code mid-syscall under `--pool=solo` (there's no separate process to signal). `run_embedding_migration_task` (`worker.py`) now wraps its entire body in a hard `SIGALRM` wall-clock deadline (`MIGRATION_HARD_DEADLINE_SECONDS`, 45 min -- generous against the real, now-fixed concurrent runtime, Unix-only via a `hasattr` guard) -- an OS signal interrupts even a blocking syscall, stronger than `asyncio.wait_for` alone can guarantee for something stuck outside the event loop's own cooperative scheduling. This is the actual guarantee; the cancel button just means the admin doesn't have to sit and wait for it blind.
3. **No visibility into the skip/process split**, raised live by the product owner wanting to actually SEE what a re-run was doing, not just trust the aggregate numbers. `EmbeddingMigrationReport` gained `*_skipped` fields (new `_COUNT_*_ELIGIBLE` queries compare against each incremental SELECT's own row count); the `on_progress` callback gained a `skipped` parameter; the Maintenance page's live progress bar and final report both now show e.g. "320/1,192 · 20,341 skipped".

Separately, also fixed a real, live-discovered usability gap: an admin with zero SSH/Dokploy/hosting-provider access had no way to check whether this server could fit a self-hosted embedding model (the alternative to the whole Gemini-migration path, raised again mid-incident) -- `GET /embedding-migration/server-resources` (new `app/services/server_resources.py`, stdlib-only: `/proc/meminfo` + `shutil.disk_usage`) reads live RAM/disk straight from the same container the Celery worker runs in and shows it on the Maintenance page with a plain fit/no-fit verdict, closing that question without needing any infra access at all.

Full suite green; `black`/`ruff` clean; admin `tsc --noEmit` clean.

**9.56 — §9.55's Cancel button turned out not to actually cancel anything: Celery's `revoke(terminate=True)` is a documented no-op under `--pool=solo` (2026-10).**
Live-confirmed the same day: Cancel returned success (lock cleared, 200 response) but the very next "Run" got stuck the exact same way, immediately. Root cause, found in Celery's own pool-support documentation rather than guessed at: `terminate=True` is only honored by the `prefork`/`eventlet` pools -- **never** `solo`. The original wedged task's Python code kept running regardless of revoke, permanently occupying the single worker thread this process has, so every subsequent run just queued silently behind it again -- indistinguishable from "stuck" either way.

`--pool=solo` itself is correct and deliberate for the MAIN `celery-worker` (`docker-compose.prod.yml`'s own comment: the process-local `GEMINI_CALLS_PER_MINUTE` limiter assumes exactly one task runs at a time, so switching it to `prefork` would let scrape/cutover/etc race with uncoordinated Gemini budgets -- a real, previously-fixed incident). Rather than touch that, `run_embedding_migration_task` now routes to its own dedicated queue (`@celery_app.task(..., queue="embedding_migration")`), consumed by a brand new, separate worker service, `celery-worker-migration` (`docker-compose.prod.yml`, same image, `--pool=prefork --concurrency=1`) -- `concurrency=1` keeps "one migration at a time" explicit here too, on top of the Redis SET-NX lock that's the actual enforcement. The main `celery-worker` never sees migration tasks (no `-Q` flag, so it only ever consumes the default queue) and this new one never sees scrape/cutover/purge/etc -- each worker's own task-rate assumptions stay intact, untouched by the other.

Real gap caught while writing this up: local dev's single Celery worker (`docs/local-dev.md`, `Makefile`'s `make worker`) had no `-Q` flag either, so a dev running the usual one-worker setup would never have had `run_embedding_migration_task` picked up at all once this queue split landed. Fixed both to `-Q celery,embedding_migration` -- local dev keeps one worker handling everything (no need for the prod-only prefork/solo split there), it just has to ask for both queues explicitly now.

Entirely deployed via the existing `git push` -> GitHub Actions -> `docker compose up -d --build` flow (confirmed by reading `.github/workflows/deploy.yml` directly, not assumed) -- a new service in `docker-compose.prod.yml` is picked up and started automatically on the next push, no manual Dokploy/SSH step required, which mattered here since the admin had no infra access at all.

Full suite green; `black`/`ruff` clean; `docker compose -f docker-compose.prod.yml config` validated clean.

**9.57 — real root cause still unknown after all of §9.51-9.56: no visibility into the actual error TEXT behind a run's batch failures, and a 45-minute hard deadline that was itself cutting a genuinely-still-working run off mid-flight (2026-10).**
Two more real runs after §9.56's dedicated-worker fix: the first (before this fix) reached "128/21533, 671 batch errors" -- almost everything failed. The second reached "~1900 processed" (the progress bar's own "done" count, which is attempted, not necessarily successful) before the 10-min *frontend* poll ceiling expired; refreshing to resume watching later showed only **288** rows actually confirmed `embedding_model='gemini'` -- far fewer than either "done" number, meaning most "processed" batches in that run never actually succeeded. The Activity log's "finished" entry only ever logged an error COUNT, never the real exception text, so every attempt to diagnose this was a guess rather than evidence.

Root-caused (partially) what's cutting runs short, even without the error text yet: `MIGRATION_HARD_DEADLINE_SECONDS` was set to 45 minutes based on an early, optimistic throughput estimate -- the real production chunk total (~21,500, confirmed live, §9.53's correction) legitimately needs much longer even with the 12-key concurrency fix. A run that's still genuinely working past 45 minutes gets its entire in-flight batch set (up to 12, running concurrently) killed simultaneously by the hard alarm -- which looks exactly like a burst of real errors in the Activity log, because it is one, just a self-inflicted one from too short a ceiling, not a sign anything was actually broken.

Two fixes, both aimed at finally getting real diagnostic signal instead of guessing again:
1. **`MIGRATION_HARD_DEADLINE_SECONDS` raised from 45 minutes to 3 hours** (worker.py) -- still a pure backstop against a genuine hang (per §9.55's own reasoning), not a target duration; raising it costs nothing when a run finishes faster, and the dedicated migration worker (§9.56) means a long run here still can't block scrape/cutover/purge on the main worker. The Maintenance page's own poll ceiling (`EMBEDDING_MIGRATION_MAX_POLL_ATTEMPTS`) was raised to match (3 hours), so the frontend stops showing "taking longer than expected" for a run that's still genuinely, healthily working.
2. **The Activity log's "finished" entry now includes the first real error message**, not just a count (`activity.log_action`'s own `detail` column is capped at 500 chars, so one representative error -- most failures in one run tend to share the same root cause -- rather than the whole list). This is what will actually let the next investigation be evidence-based instead of another guess.

Full suite green; `black`/`ruff` clean; admin `tsc --noEmit` clean.

**9.58 — Maintenance given its own Access Control permission keys, and a real "Run" click's plain 500 -- with nothing logged anywhere -- got the same error-visibility treatment §9.57 gave the task itself (2026-10).**
Real request: Maintenance (embedding-migration run/cancel/current/server-resources) previously reused `universities:read`/`write`, so there was no way to grant someone access to it specifically without also granting full university management, or to revoke it without taking that away too. New `maintenance:read`/`maintenance:write` keys (migration `6babe324d7f8`, granted to `admin` only by default, same pattern as `course_entries:*`/`scrape_activity:read`'s own additions) -- Access Control's permission list is driven entirely by `ALL_PERMISSION_KEYS` (`GET /admin/permissions`), so these show up there automatically as independent per-role toggles, no frontend hardcoding needed.

Same day, a real click of "Run Embedding Migration" (with Force checked) returned a bare `500` with zero detail -- nothing in the Activity log, nothing informative in the UI. Reproducing the exact call chain locally (`apply_async`, then `activity.log_action`) raised nothing -- the real cause is still unconfirmed. Rather than guess again, `POST /embedding-migration/run` now wraps everything after the lock acquisition in a try/except: on failure it releases the lock immediately (so a retry isn't blocked by a lock acquired for a run that never actually started), logs a new `embedding_migration_failed_to_start` Activity entry with the real exception text, and returns a readable `HTTPException` detail instead of a bare 500 -- the same error-visibility principle §9.57 already applied to the task's own "finished" log, now covering the enqueue path too. The next real failure will finally be evidence, not another guess.

Also hit, unrelated to any code change: `black` stopped working entirely on the Windows dev machine mid-session -- a Windows Application Control policy started blocking one of its DLLs (`handle_ipynb_magics`). `ruff` was used in its place for the affected commits; worth a real fix (or at least re-checking `black --check .` once it's unblocked) next time this machine is touched.

Full suite green; `ruff` clean (`black` unavailable, see above); admin `tsc --noEmit` clean; verified the new migration's upgrade/downgrade/upgrade cycle against the real local DB.

**9.59 — the §9.51-9.58 embedding-migration admin tool (and its dedicated `celery-worker-migration` container) removed entirely: a one-time fix, already run to completion, not needed again (2026-10).**
Real request, prompted by a DevOps complaint about production running too many containers and builds taking too long: a codebase/infra audit found this one-off tool -- built to recover from a single Pinecone e5-quota incident -- was the one real, safe-to-remove piece of standing complexity (everything else audited, including the other 6 containers and both backend/frontend dependency lists, was already lean and had its own documented reason to exist). Confirmed with the product owner the tool won't be needed again before removing it.

Removed: `app/services/embedding_migration.py`, `app/api/routes/embedding_migration.py` (and its router registration), `app/services/server_resources.py` (used only by that route), `get_embedder_pool` (`gemini_embed.py` -- used only by the removed tool; `get_embedder`, the one every real embed call site uses, is untouched), `worker.py`'s `run_embedding_migration_task`/`_run_embedding_migration_with_fresh_engine`/`EmbeddingMigrationHardTimeoutError`/`MIGRATION_HARD_DEADLINE_SECONDS` and its now-unused `signal` import, the `celery-worker-migration` service (`docker-compose.prod.yml`), the Maintenance admin page + its `maintenance:read`/`maintenance:write` permission keys + its nav entry, and all of the above's dedicated tests. Migration `7c85484d8c9b` drops `embedding_model` (added by `ce1643bda2e4` for this tool's own "already migrated?" bookkeeping -- confirmed via a real grep pass that nothing else ever read or wrote it) from `university_chunks`/`alumni_profiles`/`approved_recommendations`, and deletes the `maintenance:*` grant rows (added by `6babe324d7f8`) -- same "don't keep a column/permission with no live reader" discipline as `9c17e9a84bd1` earlier the same day.

Same audit also found a real, unrelated build-speed bug: `nginx`'s build context (`docker-compose.prod.yml`, `context: .`) had no root-level `.dockerignore`, so every `--build` sent the ENTIRE repo -- 1.3GB on a real dev machine (`.venv`, both `node_modules`, `.next`, `.git`) -- to the Docker daemon just to build an image that only ever touches `frontend/widget/` + `nginx/Dockerfile` + `nginx.conf`. New root `.dockerignore` fixes this; `backend`/`admin-frontend` already had their own correct ones, this gap was root-context-only.

Explicitly NOT done, by the product owner's own call: rewriting git history to purge old large binaries already committed in past commits (a real uploaded alumni PDF among them) -- would require a force-push, which `CLAUDE.md` forbids under any circumstance, and would also diverge the VPS's own existing clone. Left as-is; `.gitignore` already stops new ones from landing.

Full suite green; `black`/`ruff` clean; admin `tsc --noEmit` clean; verified the new migration's upgrade/downgrade/upgrade cycle against the real local DB; `docker compose -f docker-compose.prod.yml config` validated clean.

**9.60 — matching now honours "I have an MOI letter / my education was in English", and a student's upload is capped at 25 MB in total (2026-10).**
The demo script described MOI-aware matching that did not exist: Category B classified a student with no English test as `waived` / `moi_accepted` / `conditional_admission_pathway` and told them so, but `/matching/search` never read any of it, so a student relying on an MOI letter could be matched to a university that explicitly refuses MOI. `university_metadata.moi_allowed` already existed (nullable, extracted by the scrape delta-check). `_fixed_constraint_predicates` now adds `(moi_allowed IS NULL OR moi_allowed = TRUE)` when `english_test is None` and the student set `previous_education_fully_english` or `moi_accepted`. Decisions worth remembering: (1) NULL passes, same "unconfirmed never excludes" convention as every other predicate; (2) both the waived and the MOI-letter signal are treated alike, because a fully-English education is proven to a university the same way an MOI letter is; (3) the `conditional_admission_pathway` student gets no filter, since nothing on the university side records which universities run such a pathway; (4) it sits in the fixed-constraint half, so the near-miss pool keeps it (no gap type could express "take IELTS instead"); (5) a real score always wins over a stale `moi_accepted` flag. The same pass changed the student document upload's size rule: the widget advertised "up to 25 MB each" while the shared 15 MB per-file `alumni_intake.MAX_DOCUMENT_BYTES` rejected files it invited, and a per-file cap of 25 MB is far more than a transcript or CV needs. It is now one cap on the TOTAL of everything uploaded in one go (`STUDENT_MAX_TOTAL_UPLOAD_BYTES = 25 MB`), enforced in the widget as files are added (a file that would push the running total over is left out with a notice) and again in `submit_documents` (HTTP 413, before anything is read or stored). Images are no longer accepted by the widget's upload step at all.

**9.61 — an alumnus stored for a student did not match that same student's profile: the 0.78 alumni threshold sat on a knife edge after the move to Gemini embeddings, and nationality was compared by exact text (2026-10-20).**
A real report: an alumni profile (outcome Northumbria University, London Campus) was re-entered in the widget as a student and the result was all `university_fallback`, never the alumnus. Measured with the app's own embedder (`gemini-embedding-001`) on the 7 usable alumni in the dev database, each scored against a query built from its OWN fields: the same person's story scored 0.770 to 0.801 (2 of 7 under the 0.78 bar), other people's stories averaged 0.666 (worst case 0.802, always a near-identical major). 0.78 was set against Pinecone's hosted e5 scores before 9.51; Gemini scores the same pairs lower, and a field changing wording ("BBA" vs "Bachelor of Business Administration", a missing course or nationality) moved a same-person score by up to 0.03. `alumni_match_threshold` is now **0.75** (also the approved tier's bar, same setting). It is a 7-row estimate -- re-measure as real alumni volume grows; the CGPA/English closeness check still decides how confidently a candidate is described. Second cause: the alumni and approved hard filters excluded a row on `LOWER(TRIM(nationality)) = student_nationality`, but the widget collects a country name ("Bangladesh") while a passport-derived alumni value is usually the demonym ("Bangladeshi"). Nationality is now compared in Python by `nationality_compatible` (country plus a short demonym ending, or a listed irregular pair such as China/Chinese; "Niger" and "Nigeria" stay different; unknown on either side never excludes). The cache version moved to v3 so results cached under the old rules are not served. Same day, earlier: alumni/approved changes now flush the search cache (a profile searched before its alumnus existed kept the old answer for 24 h). Residual risk: an unusual spelling the demonym rule does not cover still reads as a mismatch. The university threshold (0.85) was deliberately left alone: re-measured with Gemini, the best chunk scores only 0.61 to 0.68 for every student/university pair and does not rank a relevant university above an irrelevant one, so every Tier 3 candidate stays an honest "Other option to consider"; lowering the bar would label evidence-free matches as strong. `.env.prod` on the server also sets `ALUMNI_MATCH_THRESHOLD` explicitly, which overrides the code default -- it must be changed there too (or the line removed).

**9.62 — a production deploy got OOM-killed (exit 137) mid-build: `backend` and `celery-worker` were building the identical Dockerfile twice, in parallel (2026-10-24).**
`backend/Dockerfile`'s own header comment has always said "one image, two processes" (celery-worker just overrides `CMD`), but `docker-compose.prod.yml` never actually implemented that -- both services had their own `build: context: ./backend` block with no shared `image:` tag, so Compose treated them as two independent images. On a build with no warm cache, both ran the Dockerfile's `apt-get install tesseract-ocr curl` step (~70 transitive packages, ~33 MB) fully and concurrently, at the same time `admin-frontend`'s memory-heavy `npm run build` was also running (all 4 services build in parallel by default) -- real log: `tesseract-ocr`'s apt-get hung 14 minutes at "Preconfiguring packages" then was `Killed`, build exit 137, classic OOM-killer signature on the VPS. Confirmed by diff of the same failing log: `nginx` (widget) and `admin-frontend` both built clean in the exact same run -- this was never a code defect in the pushed change, purely duplicated build work. Fix: both `backend` and `celery-worker` now set the identical explicit `image: ai-recom-backend:latest`, which makes Compose build the Dockerfile once and reuse it for both containers -- verified locally with `docker compose build --no-cache backend celery-worker`: the `apt-get install` line now appears exactly once in the build log, not twice. Halves peak build-time RAM/network/CPU on every future deploy, not just a one-off retry. Same day, two more deploys still failed on `pip install` itself -- the VPS's network stalled mid-download (a 3.8MB package transferring under 1MB after 180s+, then timing out) even after raising pip's own `--timeout`/`--retries`, because those flags only cover a failed connection ATTEMPT, not a stall mid-stream once a download is already in progress. `pip install` now runs in a 3-attempt shell retry loop with pip's cache left ON across attempts (not `--no-cache-dir`) so a retry doesn't re-download packages that already succeeded, purged at the end so the final image stays the same size.

**9.63 — the Cloudflare R2 upload backend (minio) removed entirely -- unused weight on an already slow/fragile backend build (2026-10-24).**
CRM has been the sole LIVE upload path since 2026-10-01 (9.4x's own switch); R2/`minio` was only ever being kept around as file_storage.py's own documented "one-field revert" safety net, never actually exercised in production since that switch. Looking at exactly what minio was costing an already-failing build the same day as 9.62's two fixes, the answer was "nothing earned, real weight paid on every single deploy" -- removed outright rather than kept "just in case." Deleted: the `minio` pip dependency, `R2FileStorage` (the whole class), the `Minio` import, and the `r2_account_id`/`r2_access_key_id`/`r2_secret_access_key`/`r2_bucket_name` config fields (grepped first to confirm those four were read ONLY by R2FileStorage's own constructor, nothing else). `get_file_storage` now raises `FileStorageNotConfiguredError` for any `file_storage_provider` other than `"crm"`, instead of falling through to an R2 branch.

Deliberately NOT removed: `resolve_r2_url` and the `r2_public_base_url` setting. Real `student_submission_documents` rows written before the 2026-10-01 switch carry an `r2://<key>` storage_path, and the download-proxy route (`student_submission_admin.py`) still resolves those back to a real, fetchable URL on every request -- `resolve_r2_url` is a pure string function (no minio import, no network call), so keeping it costs nothing, but deleting it would have silently broken downloading every student document uploaded in that three-week R2 window. This is a read-only historical-data accommodation, not R2 staying a live upload backend in disguise -- `get_file_storage` has no path that returns anything R2-backed any more.

---

## 10. Suggested Team Split (if team size allows)

| Track | Focus | Sprints most active |
|---|---|---|
| Backend Engineer A | Ingestion pipeline, freshness/cutover, admin panel | 0–4 |
| Backend Engineer B | Alumni pipeline, matching engine, delivery | 5, 7–9 |
| Frontend Engineer | Admin UI, student widget | 1, 3, 4, 6 |
| Data/AI Engineer | Extraction prompts, embeddings, reasoning prompts, program tagging | throughout, heaviest 2, 5, 7, 8 |
| DevOps/QA | Infra, CI/CD, edge-case testing, load testing | 0, 3, 4, 9, 10 |

A team of 2–3 engineers can run this sequentially in roughly the sprint order above. A team of 4–5 can parallelize tracks and compress to ~12–14 weeks.


---

## 11. Intake-based course model (2026-12, branch `feature/intake-based-courses`)

Not merged to `main`. Decisions and the code-verified Phase 0 findings live in
`docs/adr-intake-based-courses.md`; this is the build log.

**Rollout rules set by the product owner:** migrations are written and verified
(up/down/up) only against a blank local database (`ai_recom_blank`, same local
Postgres container as `ai_recom`, created with `CREATE DATABASE`); never against
the real database. One university at a time, its old data cleared first and
re-entered from scratch. No auto-cutover; cutover stays manual. Firecrawl is
dropped for the new feature only.

- **Phase 0 (done):** ADR + branch. Finding that reshaped the plan: scrape
  supersede and cutover are already per-source, so a chunk-level `intake_id` is
  unnecessary -- one pdf_source per intake is enough.
- **Phase 1 (done):** migration `a0b2426d0b29` (`course`, `course_intake`,
  `course_source`, `course_intake_history`), `app/services/courses.py`,
  `/universities/{id}/courses` routes (list is paginated and summary-only;
  identity key includes campus + study mode; edits lock fields against scrape and
  write history; reactivation refused until data changed since deactivation).
  Reuses the existing `course_entries:*` permission keys (no RBAC migration).
  Verified up/down/up on the blank DB; unit/route tests plus a real-Postgres
  smoke test. The smoke test caught a real bug the mocked tests could not: an
  untyped `:status` parameter used in both an assignment and a `CASE` comparison
  fails under asyncpg ("could not determine data type") -- cast it explicitly.
- **Blank-DB gotcha:** running every migration from scratch needs
  `BOOTSTRAP_ADMIN_EMAIL`/`BOOTSTRAP_ADMIN_PASSWORD` set (migration
  `a1c7e5f92d34` refuses to leave `admin_users` empty). Use throwaway values for
  a local blank DB.
- **Finding for Phase 2:** the legacy re-push flags the OLD pdf_source first, and
  flagging cascades to its LIVE chunks immediately -- so students lose that
  data before the new chunks are cut over. The intake push must instead
  replace content under the SAME `pdf_id` (`pdf_sources.replace_pdf_content`) and
  scrape just that id, so live chunks stay live until the manual cutover.
- **Phase 2 (done):** `run_scrape(skip_delta_check=...)` (+ worker task kwarg) so an
  intake PDF's course-level numbers are never proposed as university-level
  metadata; `app/services/intake_pdf.py` (deterministic per-intake PDF: intake
  label in the title and every section heading, absence stated not invented, `£`
  written as `GBP` for xhtml2pdf); `app/services/intake_push.py` (push replaces
  content under the SAME `pdf_id` and scrapes only that id; a removed source gets a
  NEW one rather than being resurrected; deactivate flags the source first and a
  failed flag leaves the intake active; delete flags first = Pinecone before
  Postgres; a busy scrape lock reports `busy` instead of failing). Routes:
  `POST .../intakes/{id}/push`, `DELETE` for intake/course
  (`course_entries:delete`), status change now goes through the orchestrator.
  Real-Postgres smoke tests prove one source per intake, no cross-intake bleed,
  re-push keeps the pdf_id, and the flag-before-delete order.
- **Order note:** the admin UI (ADR phase 3) is built AFTER the discovery/extractor
  and run-engine backends (phases 4-5), because its screens (needs-paste tab,
  run progress) are views over those endpoints.
- **Phase 4a (done): fetch, discover, extract, ingest (backend, no HTTP routes yet).**
  - `page_fetch.py`: httpx + a small lxml HTML->text converter (no browser, no new
    heavy dependency: `lxml` was already in the image via python-docx and is now a
    declared direct dependency). Thin/blocked/gone are *results*, not exceptions; robots.txt
    honoured, per-host interval, body cap, bounded retries, SSRF guard (public http(s) hosts
    only). Thin-content detection is code (length + course vocabulary), never AI.
  - `sitemap_discovery.py`: robots `Sitemap:` -> nested sitemap indexes (XXE-safe parser,
    gzip, loop/size caps) -> code pre-filter -> the AI classifies the URL list only, by
    NUMBERED INDEX, so a URL not in the sitemap can never come back.
  - `course_extraction.py`: the LLM proposes 0..N courses per page; code verifies. Every
    text field needs a quote that really occurs in the page (matching ignores case,
    punctuation, smart quotes), every number in a value must occur in the page, course
    name/intake/dates/scholarships must be on the page, a HOME-only fee is dropped, a fee
    labelled for a different academic year than the intake is dropped, a single un-labelled
    fee is inherited by the page's intakes (provenance `scrape_inherited`), >8 courses = a
    listing page.
  - `course_ingest.py`: match by identity key else create an AI-created course; null never
    overwrites; a hand-edited (locked) field is never overwritten by a scrape and the
    disagreement is reported; unchanged refreshes write no history. A successful refresh
    (even with identical data) counts as fresh for reactivation; a failed one does not.
  - Real-DB bug the smoke test caught again: `CASE WHEN :state = 'ok'` with an untyped
    parameter (same class as Phase 1) -- cast explicitly.


### 11.x Phases 4b/5: discovery persistence + durable refresh runs (2026-12-05)

- Migration `b7d41c9e5a02` (`discovered_url`, `refresh_run`, `refresh_run_item`), verified up/down/up on the blank DB.
- `course_discovery.py`: persists the sitemap discovery and diffs it (new/changed/gone). "Gone" is only
  declared when the sitemap was read completely (a truncated read would mark every unread URL gone).
  Quota failure during classification persists nothing.
- `refresh_engine.py`: item = page URL; pause on `LLMRateLimitError` (item returns to pending);
  thin/blocked -> `needs_paste`; gone/fetch/extract failure -> `skipped`; unexpected exception on one page
  never stops the batch; unchanged content hash -> no AI call; ONE scrape enqueued at the end for all pushed
  pdf ids (`intake_push.enqueue_scrape_many`; `push_intake(enqueue=False)` for runs).
- `apply_page(only_intake_ids=...)`: scoped refresh never creates courses/intakes and never touches other
  intakes the page also lists; the page's `course_source` hash is only updated when an in-scope intake was
  processed (otherwise a later full run would wrongly see the page as unchanged).
- Pasted text is used once and never stored -> a later run cannot silently reuse stale text; a refresh of a
  page whose live fetch is thin asks for a fresh paste again.
- Routes: `/universities/{id}/course-sources/{discovery,discovered,discovered/state,runs,runs/latest,
  runs/{id},runs/{id}/items,runs/{id}/resume,runs/{id}/cancel,runs/{id}/items/{item}/paste}`.
- Beat: `resume_paused_course_runs` every 30 min (needs a celery beat process; manual resume works without).
- Gotcha repeated: asyncpg untyped parameter in assignment + CASE -> `CAST(:x AS VARCHAR)`.
- Process note: running `black` on `tests/` reformatted unrelated files; format only the files you touched.

### 11.y Phase 3: admin UI (2026-12-05)

- `frontend/admin/src/lib/api/courses.ts` (Zod schemas mirroring the backend + `coursesApi`); pages
  `/universities/[id]/courses` (paginated summary list, search, manual add, discovery + run panel) and
  `/universities/[id]/courses/[courseId]` (course fields, one editor card per intake: narrative paragraphs,
  dates, scholarships, source labels, Save / Send to staging / Refresh from website / Deactivate-Reactivate).
  Components in `src/components/courses/`. Entry link added on the university detail page.
- The run panel polls a small status endpoint every 4 s ONLY while a run/discovery is active; needs-paste and
  skipped pages show a per-URL paste box (min 200 chars, matching the backend).
- Verified: `npx tsc --noEmit` clean. NOT verified in a browser (needs an admin login + running stack).
- Dev Pinecone is the same project as prod (cannot be split: free tier is at its 5-index cap and the dev data
  would be lost). Decision 2026-12-05: never touch existing data; real tests use a brand-new test university only.

### 11.z University requirements rollup (2026-12-05)

- Intake data is narrative text per course, so the university-level minimums (IELTS, PTE, fee, scholarship...)
  were not filled by anything after the intake flow skips the scrape delta-check. `services/requirements_rollup.py`
  now asks the SAME extraction as the delta-check (`metadata_delta.extract_metadata`) about each active intake
  (identical texts are asked once) and combines the answers in code, by the admin's rule: **numbers = lowest
  stated value, 0/unstated ignored; booleans = True if any intake says True (False is never proposed)**.
- The result goes to `university_metadata_staging` (Fact-check review), never the live row; the admin confirms.
- Runs automatically at the end of a completed ingest/refresh run (best effort, never fails the run) and on
  demand: `POST /universities/{id}/course-sources/requirements-rollup` (Celery `rollup_university_requirements`),
  "Fill from courses" button on the Admission requirements card.
- Quota failure mid-way stages nothing (all-or-nothing), so the queue is never left half-updated.

### 11.aa Intake dates and money folded into two paragraphs (2026-12-05)

- Decision: an intake no longer has 7 separate date fields or numeric `tuition_annual_gbp` / `deposit_amount_gbp`.
  Dates are ONE `key_dates` paragraph (application, scholarship, deposit and CAS deadlines, induction, start,
  latest arrival) written by the AI; ALL money (tuition, deposit, other charges) lives in the single `fees`
  paragraph. The per-scholarship `deadline` stays (it belongs to that scholarship).
- Extraction guards: `key_dates` is a text field, so it needs an exact supporting quote and every number in it must
  appear on the page (same guards as `fees`); the old invented-date check and numeric-headline check are gone.
  `fee_year_mismatch` / `home_fee_only` now act on `fees` only.
- Intake PDF: the "Enrolment" section is gone; "Important Dates" prints `key_dates`.
- Requirements rollup reads the `fees` paragraph (no numeric headline any more).
- Old JSON rows that still carry the removed keys are read fine (unknown keys are ignored); a re-save drops them.
  The legacy course-entries flow (CRM era, removed in phase 7) keeps its own date fields untouched.

### 11.ab Duplicate courses when the same page is run twice (2026-12-05)

- Symptom: two runs of the same course page produced the course twice (26 courses for ~16 pages).
- Cause: the identity key includes free-text `campus` and `study_mode`, and the AI words them differently on each run
  ("7 Bedford Square, London" vs "... in central London"; "Full-time" vs "Full-time, from 2 days a week").
- Fix (`course_ingest._same_page_course`, `courses.find_courses_by_source_url`): when the identity key finds nothing,
  reuse the course this exact page was already linked to (single course on both sides, or matching normalised name).
  New pages and genuinely different courses on a listing page still create new courses.
- Not fixed by this: duplicates that already exist stay until removed (deactivate/delete in the UI, or the planned
  Reset-university action). Two different pages describing the same course also still count as two courses.

### 11.ac Duplicate-proof course identity (2026-12-05, supersedes the limit noted in 11.ab)

- Requirement (admin): a course must not be duplicated however the page is reached -- re-run, paste, a different
  page, different AI wording.
- Identity key is now built from CANONICAL parts only (`courses.build_identity_key`): name (lower-case, "(Hons)"
  dropped, "1-Year Top-Up" == "Top-Up", an accelerated course stays separate), degree collapsed to a class
  (undergraduate / postgraduate / professional), study mode collapsed to full time / part time / blended / online.
- Campus is free text so it is NOT in the base key; `courses.resolve_identity` treats two campus strings as the same
  place when more than half of the smaller word set is shared ("London" ~ "7 Bedford Square, central London";
  "Birmingham" != "London"; "Greenwich, London" != "7 Bedford Square, London"). Only a clearly different campus
  creates a separate course (key gets a campus suffix). Used by create, update and ingest alike; the unique
  constraint still guards races (`CourseAlreadyExistsError` -> ingest re-reads the existing course).
- Migration `c3a5e70d19b4` recomputes existing keys; pre-existing duplicates are NOT merged/deleted, they get a
  `|dup<id>` suffix so they stay visible (blank dev DB: 26 courses -> 12 real + 14 `dup`).
- Paste bug fixed: a pasted page was never marked ingested, so the next "Create courses" run asked for the same
  paste again. Ingest runs now select only accepted pages with no `last_ingested_at` AND no linked `course_source`;
  `paste_item` marks the page ingested. Changed pages are the refresh run's job, not ingest's.
- Known remaining limit: the same course worded with genuinely different names (not just casing / hons / duration
  prefix) is still two courses; the admin sees both and can deactivate one.

### 11.ad Manual course form = same fields as the AI, plus AI rewrite (2026-12-05)

- The "New course" form now asks for the first intake (month, year) and every narrative field the AI fills
  (academic / English / country-specific / additional requirements, fees, key dates, accommodation, required
  documents). On create: course + intake are created, the typed text goes through `intake_rewrite.rewrite_intake`
  (one AI call), the result is saved, and the admin lands on the course page to review, then "Send to staging".
- Guard (`intake_rewrite.apply_rewrite`): a rewritten field is accepted only if its set of numbers equals the typed
  one (no number/date added, dropped or changed); otherwise the typed text is kept for that field and reported.
  AI unavailable -> the typed text is saved unchanged.
- Same rewrite is a "Rewrite with AI" button in the intake editor: `POST .../intakes/{id}/rewrite` takes the
  editor's current (unsaved) text and returns the result for review; nothing is saved until the admin presses Save.
- The PDF itself is still made by "Send to staging" (it writes staging chunks to Pinecone), not at create time.

### 11.ae Official website is never scraped (2026-12-05)

- The "Official website" card used to add the root URL to the whitelist and scrape it (3 staging chunks + a
  fee proposal from a homepage). A root domain has nothing worth scraping, so that is gone.
- The website is now `university_metadata.official_website` (migration `d4b7f2a91c58`, additive), saved via
  `PUT /universities/{id}/course-sources/website`. It is NOT a whitelist row, so no scrape (single or full) can
  ever read it. `resolve_base_url` uses it first and falls back to the first active whitelist link for
  universities set up before this field existed.
- Setup now = save website + start course-page discovery. Admission requirements come from the courses
  (`requirements_rollup`, roadmap 11.z), not from the site root.
- Old data on the blank dev DB from the earlier behaviour (the root link in the whitelist and its 3 staging chunks)
  is left as is; remove the link in "Approved web pages" (Remove = flag, restorable) if unwanted.

### 11.af One-click setup runs the whole chain (2026-12-05)

- The Official website card now does: save website -> find course pages (discovery) -> accept every new
  `course_detail` page -> start an ingest run and follow it to the end (progress counts, needs-paste hint).
  The requirements rollup (11.z) runs on the worker when that run finishes, so the proposals appear in
  Fact-check review. Each step is shown with its state in the card.
- The chain is driven from the browser only for display: the discovery task and the ingest run are durable on the
  server, so closing the tab does not stop them (progress is visible in Courses and intakes).
- Gotcha: the worker keeps the OLD code until restarted. After a backend change the Celery worker must be restarted
  too, otherwise a task (e.g. discovery) runs old logic ("no website known" right after the field was added).

### 11.ag Simplification pass after admin feedback (2026-12-05)

- **Add course manually** = paste everything about the course (all intakes together) -> `POST .../courses/from-text`
  -> the SAME extraction + guards + apply as a website page (`refresh_engine.add_from_text`). The AI separates the
  intakes; an existing course is updated, not duplicated; PDFs are pushed and one scrape enqueued. The old
  field-by-field form (and its rewrite-on-create) is gone; "Rewrite with AI" stays in the intake editor.
- **Re-checking pages by content hash**: an ingest run now covers every accepted course page again. Page text is
  fetched and hashed; same hash as the stored source -> no AI call, no update; changed or new -> extract and apply
  (hand-edited fields stay locked). A page that is too thin to read live but already became a course (pasted
  earlier) is "unverifiable" and is NOT asked for again (a refresh run still asks, that is an explicit re-read).
  Supersedes the 11.ac "only never-ingested pages" selection.
- **Facts fill in page by page, automatically**: after each page is applied, the facts in that page's intakes are
  read (`requirements_rollup.apply_for_intakes`) and written straight to the university's requirement fields:
  a number only if the field is empty or the new value is LOWER, a boolean only when it becomes True. No
  fact-check step; every write is kept in `university_metadata_staging` history. This replaces the end-of-run
  rollup and the proposals (11.z); the "Fill from courses" button now writes directly too.
- UI: "Run #N: status" pill removed; "Pages needing attention" URLs are clickable.

### 11.ah Add course manually is its own page (2026-12-06)

- "Add course manually" opens `/universities/[id]/courses/new`: the original course info form (name, degree level, campus, study mode, duration) plus one large text area holding all intakes together. `POST /courses/from-text` prepends the form values as a header to the pasted text, then runs the same page pipeline (AI splits it intake by intake; existing course is updated, never duplicated).
- Re-check visibility: the courses page shows "What the last check found" (pages unchanged and kept, intakes updated with number of fields replaced, new intakes/courses), computed from the run items. Rule unchanged: a newer differing value replaces the old one unless hand-edited (locked); empty never overwrites; identical page hash = no AI call.

### 11.ai One-link manual scrape + UTF-8-first page decoding (2026-12-06)

- Courses page: "Scrape one link manually" field. `POST /course-sources/runs` accepts `page_url` (ingest mode); the run then holds only that URL (scope `{"page_url": ...}`), so the same fetch -> hash check -> AI extract -> apply -> fact fill flow runs for that one page and nothing else.
- `page_fetch.decode_body` decodes UTF-8 strictly first and only then falls back to the header charset: servers that declare ISO-8859-1 for a UTF-8 page were turning an em dash into mojibake.

### 11.aj Intakes page: refresh one intake period across every university (2026-12-06)

- New sidebar page `/intakes` (backend `routes/course_intakes.py`, `services/intake_overview.py`). Lists every active (month, year) with its university / course / intake counts. "Refresh all" creates one ordinary refresh run per university limited to that month+year (scope now also stores `month`/`year`), so the same flow applies: hash check -> AI only for changed pages -> merge -> per-intake PDF -> staging. Nothing goes live until each university is published, same as before.
- Per-university status shows run state, item counts, staged chunks (link to publish) and every stuck page with its error; a university that already has a run going is reported, not doubled.
- University list: new "N intakes" badge; the old CRM "Needs scrape" filter became "Staged, waiting to publish" and "Pages to paste".
- The old Course Entries pages and CRM import were removed (commit 2df0ad8).


### 11.ak Intake branch merged into main (2026-12-09)

- `feature/intake-one-click` merged into `main` (0a45855). `main` had been merged into the branch first. The old Course Entries pages, `routes/course_entries.py` and the CRM course import are gone.
- Migrations are additive and run on backend boot (`alembic upgrade head`); the beat timer for resuming paused runs is already in the worker command (`--beat`).

### 11.al Delete old data without deleting the university (2026-12-08)

- `services/old_data.py`, `routes/old_data.py`, Celery task `delete_old_data`, admin dialog `OldDataDialog`. "Old" = chunks/PDFs not equal to any `course_intake.pushed_pdf_source_id`, all whitelist links, all `university_pdf_course_entries`; requirement columns are cleared only when asked. The first whitelist link is saved as `official_website` when none is set.
- Pinecone first, then Postgres (CLAUDE.md rule). Name must be typed exactly. Verified on the dev Pinecone: 1 old vector removed, the 15 intake vectors, 5 course rows and the university kept.
- Decision: this and Purge are the only hard deletes.

### 11.am Real-site test fixes (Greenwich, 2026-12-08/09)

Found by running the whole flow on a real university:
- Most courses had no intake: a page states the entry year once ("entry year 2027/28") and the start month elsewhere. Now joined (August to December take the first year, January to July the second). A page with two entry years is not read.
- Fee tables: the model rewords them, so the exact-quote check dropped tuition. A reworded fee is now kept when every amount is on the page, and flagged `fee_quote_not_exact` for review.
- A pre-sessional English score (IELTS 5.0 / 4.5) was taken as the course requirement; such facts are dropped.
- The same course was created twice when the AI wrote "MSc in X" and "MSc X" for one page. Matching against courses already linked to that page now ignores in/of/and/the; the degree level must still agree. Rows created before this fix are not merged automatically.
- Open days, open evenings, campus tours and webinars are removed from key dates; a fund total ("3.3 million") is not a scholarship. Prompt rule plus a code guard.
- Gemini free keys: many 429/503 answers, so a full run takes hours. Runs pause and resume by themselves.
- Not fixed: a scholarship text that mentions another year (for example September 2026) is kept, because it may be that year's real award.

### 11.an A discovery that stopped without finishing no longer blocks the next one (2026-12-09)

- Found on the live site: "Find the course pages" stayed on "Working…" and a new press answered "discovery already running". The status is a Redis key set to `running` with a one-hour lifetime; when the worker is restarted or killed mid-search (a deploy does this) nothing ever replaces it, so the university was locked out for up to an hour.
- A `running` status older than 15 minutes is now treated as stopped: the status endpoint reports `failed / stalled` and a new discovery may start. The age is read from the key's remaining lifetime, so a key written before this fix is covered too. A search that is only slow still finishes and overwrites the status.
- Not known from here: whether the DePaul search itself was slow (up to 13 AI classification calls in a row, on rate-limited keys) or its worker died. The worker log on the server tells which.


### 11.ao Root cause of "Find the course pages" hanging on the live site (2026-12-09)

- Measured on DePaul's own site: reading the sitemap takes about 3 seconds (5742 URLs, 1500 candidates) and each of the 13 AI classification batches takes 7-16 seconds, so the search itself needs 2-3 minutes. It was not the slow part.
- The production worker is ONE process that does one job at a time (`--pool=solo`, needed because the Gemini call limiter is process-local). A course update runs until every page is done, which can be hours on free keys, and the search waited behind it with its status already saying "running".
- Fix, no server change: an update now works in 5-minute slices (`REFRESH_SLICE_SECONDS`), then goes back to the end of the queue with status `queued` / pause reason `time_slice` (the 5-minute timer leaves a `queued` run alone for 30 minutes, so it is not enqueued twice). A search or a paste queued meanwhile starts within one slice.
- The search status now says `queued` until the worker really starts it (the admin shows "Waiting for the server: another update is using it") and `running` after, so a wait can be told from a crash.
- Still true: other long jobs (alumni uploads, a scrape cutover) hold the worker the same way and are not sliced. A second worker would remove the wait entirely, but it also doubles the Gemini calls per minute and needs the server's memory, so it is a decision for the owner.

### 11.ap Admin can see what the server's worker is doing (2026-12-09)

- `GET /course-intakes/worker` (`services/worker_status.py`): jobs waiting in the Celery queue (Redis list `celery`), every `running`/`queued` update with whether its lock is held (a worker is really driving it), and every course-page search that is queued or running.
- "Find the course pages" shows it while waiting: which university is being updated, how many jobs are in line, and a warning that the worker may be down when nothing is working and the search still waits. The point is to tell a wait from a crash without server logs.

### 11.aq A page is no longer called "thin" because of its words (2026-12-10)

- Real DePaul program pages came back `needs_paste` (908 of 1,146 in one run) although they fetched fine (HTTP 200, 3,000 characters of real coursework and career text). The check wanted 3 of 14 UK-style words (`tuition`, `intake`, `ielts`, `start date`...); US program pages have none of them.
- `assess_content` now checks only the length (600 characters). A page with no course in it costs one AI call and returns nothing (`verify_extraction` guards against inventing one), which is cheaper than asking an admin to paste 900 pages. The "general page with few course words" exception in `refresh_engine` is gone with it.

### 11.ar Intakes can be a term, not only a month (2026-12-10)

- Many US pages say "Fall 2027" and never a month. `course_intake` gained `intake_term` (`fall|winter|spring|summer`); `intake_month` is now nullable; a check makes exactly one of the two set (migration `f1a6d3c8e2b4`, `docs/schema.sql`). Uniqueness is one index over (course, month or 0, term or '', year), so "October 2027" and "Fall 2027" are different intakes of the same course.
- A term is never turned into a month, and a month never into a term. Extraction keeps what the page uses; a term must be a word on the page and needs a year (the page's stated entry year fills it: fall takes the first year, the rest the second). Fee-year checks use a fixed reference month per term.
- Same flow for both: a page with a month makes a month intake, a page with a term makes a term intake. The Intakes page, "Update all", the review and the auto run take a period that is a month+year or a term+year (`month` or `term` in the request, never both). The course page's "Add an intake" has one Month-or-Term choice.
- Not done: nothing turns a term into dates, and matching never reads intakes, so this changes only the catalog and the PDFs ("Fall 2027 intake").

### 11.as Intakes page made for many periods and universities (2026-12-10)

- Periods are grouped by year (collapsible) with a search box and Months/Terms filter. A period's universities have status filters (Refreshing / Needs attention / Finished / Not started, with counts), a search box and 8 per page; each university's page list opens on demand and shows 5 pages first. The review list has a search, an "only what needs a check" tick and 5 per page. The course-pages panel pages its "needs paste" list 5 at a time and shows the real total (it used to show only the first 200).

### 11.at A course gets a term or an intake, and its own intake always wins (2026-12-10)

- A new general-page fact `start_terms` (`services/general_info.py`): a term (fall/winter/spring/summer) and year the university's pages say students can start in. It is kept only if the term word and the year are on the page.
- At the end of every update (`auto_update.join_and_push`), `add_university_terms` gives those terms to every course that has **no intake at all** (applies per degree level or named course like other general facts). A course that already has any intake, month or term, is never touched. A month the course's own page names also wins over a term on that same page. A university that states no term and no year gives nothing: the course stays without an intake (and without a PDF), never a guessed one.
- Re-running an update costs AI calls only for pages not read successfully before: a course page whose raw content is unchanged since a successful read skips the AI call (`_unchanged`). Pages that came back "no course" have no stored hash and are read again each run (open).

### 11.au Discovery no longer uses AI; pages with no important keyword are dropped (2026-12-10)

- DePaul's first real run (run 2): 908 pages "needs paste" fell to 316, but all 316 were `too_short` sub-pages of programmes (`major-requirements`, `college-core-requirements`, `*-minor`), not course pages. 654 more were still pending behind a Gemini 429.
- `services/sitemap_discovery.py`: the AI that classified URLs is gone. `classify_urls(entries)` is keyword rules over the URL path (`classify_path`): a programme token in the last segment means course page; fees / scholarship / accommodation / admissions / general by keyword; a programme sub-section (`*-requirements`, `*-minor`, `sample-schedule`, `modules`, ...) or a URL with no important keyword is dropped, so it never reaches a run or the paste list. `discover()` no longer takes an `llm`.
- `services/page_fetch.py`: `COURSE_KEYWORDS` (a large list, UK/US/AU/CA wording) and `keyword_hits`. In `refresh_engine`, a course page whose text has fewer than `MIN_KEYWORD_HITS` (5) different keywords is skipped as `not_relevant`: no AI call, not in "needs paste". The gate applies to EVERY page, fees/admissions included; only an EMPTY page (no text to judge) is exempt, so a JS-only page still asks for a paste. A dropped page's discovered URL is set to `ignored` so the next run does not fetch it again. `MIN_KEYWORD_HITS` was raised from 3 to 5 the same day (owner's call).
- Real DePaul check: programme page 14 and 25 hits; a requirements sub-page 1; a minor 3 (dropped by URL).
- Trade-off the owner chose: a page of real course content that uses none of the list's words is dropped silently. Add words to `COURSE_KEYWORDS` if one is found.
- Reverses the 2026-12-10 "length-only thin check" for non-empty pages only in the sense that relevance is now judged by keywords before the paste list; the length check itself is unchanged.

### 11.av Course runs: own model, one call at a time, patient 429 handling, daily-quota stop (2026-12-10)

- Run 3 on DePaul sat at "1 running, 680 pending" and then paused on a Gemini 429. The owner's rules for reading pages: gemini-2.5-flash-lite (or 2.5-flash), no parallel calls, a mandatory 6-10 s gap, 30-60 s wait after a 429 instead of crashing, and a stop when every key's DAILY quota is gone.
- `Settings.course_refresh_model` (default `gemini-2.5-flash-lite`), `course_refresh_gap_min/max_seconds` (6/10). `services/llm.py::get_course_refresh_llm` = `PacedStructuredLLM` (a lock, so one call at a time, random 6-10 s gap) around the normal rotating LLM with backoff 30/45/60 s and a 420 s call deadline. Only the Celery refresh worker uses it; matching, alumni and PII still use `gemini_model` (3.1-flash-lite). Pages are still one per call, never batched, so content cannot mix between pages.
- Daily quota: a 429 whose text says "PerDay"/"daily" becomes `LLMDailyQuotaError`. The key is set aside until the quota resets (midnight Pacific = 08:00 UTC winter, 07:00 summer); when every key is set aside the call fails at once with no waiting. The run is paused with `pause_reason` starting `PAUSED_QUOTA_EXCEEDED: ... until <UTC time>Z`, and the 5-minute resume timer leaves it alone until then. The run `status` stays `paused` (no new status value was invented); the reason text is what says "quota exceeded".
- Not verified against a real daily-limit 429 from Google: the "PerDay" detection assumes Google names the quota in the error text. If a daily stop shows up as an ordinary "AI quota:" pause, look at the real error and adjust `_DAILY_QUOTA_PATTERN`.
- Memory note: gemini-3.1-flash-lite was earlier found the only reliable free-tier model for other work; 2.5-flash-lite for page extraction is untested on real DePaul pages.

### 11.aw Course-run model 404 (2026-12-10)

- 11.av set `course_refresh_model` to `gemini-2.5-flash-lite`. Google answered every call 404: "no longer available to new users". On DePaul run 4, 125 real course pages were marked `skipped` (`unexpected`) and none produced a course.
- Default is now `gemini-3.1-flash-lite` (the model the rest of the app already uses). A 404 is now `LLMModelUnavailableError`: the run pauses with "AI model unavailable: ..." and the page stays pending, instead of every page being skipped one by one.
- Lesson: check a model id against a real call before making it a default; a model that exists in docs can be closed to new keys.

### 11.ax Course-run model: 3.5-flash-lite (2026-12-10)

- After 11.aw the DePaul run sat on its first page for over an hour (item attempts 16, ~one per 5-minute resume cycle). A direct one-line call on 4 keys: `gemini-3.1-flash-lite` answered 503 "high demand" / 504 on every key; `gemini-2.5-flash` and `-flash-lite` are 404 (closed to new users); `gemini-3.5-flash-lite` answered OK on every key tried. This also explains the 429/503/504 bursts seen since the start: they were the model, not the keys.
- `course_refresh_model` default is now `gemini-3.5-flash-lite`. One real extraction on the DePaul accountancy page returned the course ("Accountancy", Undergraduate); no intake because that page states none.
- Not changed: matching/alumni/PII still use `gemini_model` (3.1-flash-lite) and may hit the same 503s. A pause overwrites its reason when the resume timer requeues the run, so the admin shows "running" during such a loop.

### 11.ay Only current and upcoming data; clearer review notes (2026-12-11)

- DePaul run 5 finished: 487 done, 77 dropped by the keyword gate (`not_relevant`), 13 needs paste; 269 courses; 273 had no own intake so every one got the university's 4 terms (269 x 4 = 1076 intakes/PDFs, which is where "1076" comes from).
- `courses.period_is_past` / `only_past_academic_years`: an intake whose period has already started (a term uses its start month: fall 9, winter 1, spring 3, summer 6; a month still running is current) is dropped at extraction (`intake_in_past`), `start_terms` facts and `terms_for_course`. A fee/date text that names only earlier academic years ("2025-2026") is dropped (`fee_year_past`; general facts skip it). Nothing already stored is deleted: the existing Fall 2026 intakes stay until the owner approves a clean-up.
- Review notes: "N pages were over the limit" now says those were fees/admissions/scholarship pages left unread (the general-page cap was 80 of 271, so most facts were never read); the cap is now 300. "N pages could not be read" no longer counts pages dropped on purpose by the keyword gate.
- The Intakes page no longer shows intake counts.

### 11.az Past data removed automatically; clear facts decided by rule; 504 is transient (2026-12-11)

- Every update (`auto_update.join_and_push`) now first runs `general_info.drop_past_facts` (stored facts that name only earlier academic years, or a start term that has begun) and `auto_update.retire_past` (an intake whose period has started is deleted through `intake_push.delete_intake`: PDF source flagged in Pinecone first, then the row). `compose` also skips a fact line that names only past years. Rule: `courses.period_is_past` / `only_past_academic_years` (terms start fall 9, winter 1, spring 3, summer 6; a month still running is current; an academic year starts in August).
- Run 5's scrape task for DePaul FAILED with a raw Gemini 504 (`DEADLINE_EXCEEDED`): 504 was not in `RATE_LIMIT_STATUS_CODES`, so it crashed the task instead of backing off. 504 is now treated like 503 in `llm.py` and `gemini_embed.py`. All 1076 PDFs therefore had 0 chunks.
- `metadata_delta.auto_decision` / `auto_resolve`: a scraped value against the saved one: yes/no -> true wins, a false never decides alone; numbers -> 0 is ignored, a non-zero is accepted, and when both are set the LOWER wins. Applied right after staging in `scraping` and in `requirements_rollup`; everything else still waits for a person.
- Counting: the university card's "intakes" is now the number of DIFFERENT periods (4 for DePaul), not rows (1076). The empty "Approved web pages" card is hidden.
