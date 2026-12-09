-- ShabujGlobal AI University Recommendation System
-- Database Schema — Source of Truth
-- Drop this file at: docs/schema.sql

-- ─────────────────────────────────────────────
-- University core record
-- ─────────────────────────────────────────────
-- min_ielts_required, min_pte_required, min_ielts_equivalent_required,
-- min_cgpa_required, moi_allowed, ielts_equivalent_allowed,
-- scholarship_available, max_study_gap_years: NULL = never confirmed by a
-- real scrape/PDF delta review (see migrations a7e21d9c4f60, f8c30b6a1e92).
-- available_intakes/available_degrees: NULL = never confirmed either, but
-- note no delta-check field extracts these two yet -- NULL here is a purely
-- structural fix, not yet backed by any automatic confirmation path.
CREATE TABLE university_metadata (
    master_university_id                    VARCHAR(50) PRIMARY KEY,
    university_name                         VARCHAR(255) NOT NULL,
    min_ielts_required                      FLOAT DEFAULT NULL,
    min_pte_required                        INT DEFAULT NULL,
    min_ielts_equivalent_required           INT DEFAULT NULL,
    min_cgpa_required                       FLOAT DEFAULT NULL,
    moi_allowed                             BOOLEAN DEFAULT NULL,
    ielts_equivalent_allowed                BOOLEAN DEFAULT NULL,
    average_tuition_fee_annual_gbp          INT DEFAULT NULL,
    average_living_cost_annual_gbp          INT DEFAULT NULL,
    scholarship_available                   BOOLEAN DEFAULT NULL,
    max_study_gap_years                     INT DEFAULT NULL,
    available_intakes                       TEXT[],
    available_degrees                       TEXT[],
    country                                 VARCHAR(100),  -- nullable: not yet captured by the
                                                    -- manual create form or the scrape delta-check
                                                    -- flow (ExtractedUniversityMetadata) -- whether
                                                    -- either flow should start populating this is
                                                    -- an open question, not yet decided. Existing
                                                    -- rows are backfilled by hand, not by a migration
                                                    -- data statement.
    city                                     VARCHAR(100),  -- nullable, same status as country
                                                    -- above; populated by the Excel bootstrap-import
                                                    -- pipeline, not yet by any other flow.
    data_source                             VARCHAR(20) DEFAULT 'scraped',  -- scraped | excel_import;
                                                    -- lets a future real scrape detect-and-replace an
                                                    -- Excel-imported row instead of creating a duplicate.
    apply_url                               TEXT,  -- nullable; staff-entered, surfaced as an
                                                    -- "Apply now" link on a ranked match when present.
    course_pdf_status                       VARCHAR(20) NOT NULL DEFAULT 'pending',  -- pending |
                                                    -- partially_complete | complete -- migration
                                                    -- 9fc5c57fc33c, replacing the old course_pdf_completed
                                                    -- boolean. Fully COMPUTED, never manually forced to a
                                                    -- state the data doesn't support: 'pending' = at least
                                                    -- one course entry has zero of its counted fields
                                                    -- filled; 'partially_complete' = every course has SOME
                                                    -- data but not all are 100%; 'complete' = every
                                                    -- course's every counted field is filled -- the only
                                                    -- way to reach it, no override exists. Recomputed by
                                                    -- app.services.course_entries on every course
                                                    -- create/update/delete (same transaction as the
                                                    -- mutation), so a stale status never survives changed
                                                    -- course data.
    course_pdf_downloaded                    BOOLEAN NOT NULL DEFAULT FALSE,  -- whoever downloads the
                                                    -- course-PDF ZIP checks this off; shared across all
                                                    -- staff, not per-user. A separate, coarser concept
                                                    -- from the per-course last_downloaded_at ("New"/
                                                    -- "Updated" badges, migration 8b35c5b180c3) -- this is
                                                    -- "has the whole-university ZIP ever been grabbed",
                                                    -- not per-course. Same course-entry-mutation auto-reset
                                                    -- as course_pdf_status above (a previously-downloaded
                                                    -- ZIP is stale the moment the underlying course data
                                                    -- changes).
    last_updated                            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Website links approved for scraping
-- ─────────────────────────────────────────────
CREATE TABLE university_whitelist_urls (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    url                   TEXT NOT NULL,
    normalized_url        TEXT NOT NULL,   -- lowercase, no trailing slash
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    last_scrape_error     TEXT,            -- non-NULL = this URL failed its last scrape (after retries)
                                           -- and needs a retry; cleared on the next successful scrape.
                                           -- The rest of the run proceeds without it.
    added_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- PDFs uploaded as an alternative to scraping (2026-08-15: deferred
-- chunking -- upload only extracts + stores the raw text; the raw file
-- itself is never written to disk. A PDF mirrors a whitelist URL exactly:
-- no per-chunk row exists until the admin explicitly scrapes it, at
-- which point extracted_text is chunk_markdown()'d and staged through the
-- SAME pipeline URL-scraped content uses. There is no more "review
-- sections" step and no separate per-chunk table -- university_chunks.
-- pdf_id alone is the PDF-side identity key, exactly mirroring source_url.
-- ─────────────────────────────────────────────
CREATE TABLE university_pdf_sources (
    pdf_id                VARCHAR(50) PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    original_filename     TEXT NOT NULL,
    extracted_text        TEXT NOT NULL,   -- raw pypdf extraction, chunked at scrape time
    status                VARCHAR(20) DEFAULT 'active',  -- active | removed
    uploaded_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Course-wise PDF data sheet tool: the data team fills a structured form
-- per course; a PDF is generated fresh, in-memory, only at download time
-- (course_pdf.py) -- never a rendered/stored PDF. This row itself is still
-- deliberately hard-delete only (no lifecycle status column for the row's
-- own fields) -- but as of pushed_pdf_source_id below, a row CAN now
-- indirectly reach the chunk/Pinecone pipeline via a pushed PDF, so
-- deleting a row with one set must also flag that university_pdf_sources
-- row (app/services/course_entries.py::delete_course_entry) -- the
-- fields/JSONB data has no cascade of its own, but a pushed PDF does.
-- `fields` holds everything but course_name/degree_level as one JSONB blob
-- (CourseEntryFields), same shape as extracted_profile/confirmed_profile/
-- ai_merged_profile elsewhere in this schema; course_name/degree_level are
-- pulled out as real columns for list display, search, and the PDF filename.
CREATE TABLE university_pdf_course_entries (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    course_name           TEXT NOT NULL,
    degree_level          VARCHAR(100) NOT NULL,
    fields                JSONB NOT NULL,
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- CRM-sync pipeline additions (migration 82f4502070c3). 'manual' = built
    -- one at a time via CourseEntryForm, permanently outside the
    -- removal-detection flow below no matter what a later sync does or
    -- doesn't see. 'crm' = created by course_entry_import.py (CSV backfill
    -- or a future CRM sync) -- only these are eligible for pending_removal.
    source                VARCHAR(20) NOT NULL DEFAULT 'manual',  -- manual | crm
    crm_last_seen_at      TIMESTAMP,       -- last sync that still listed this row; only meaningful for source='crm'
    pending_removal       BOOLEAN NOT NULL DEFAULT FALSE,  -- a sync no longer saw this CRM row -- flagged for a
                                                            -- human to confirm/dismiss, NEVER auto-deleted
    -- Scrape/chunk-pipeline push tracking: which university_pdf_sources row
    -- (if any) this course's generated PDF was last pushed into. Lets a
    -- re-push auto-supersede the exact right old source (flag_pdf_removed)
    -- instead of a human hunting it down or a stale duplicate surviving.
    pushed_pdf_source_id  VARCHAR(50) REFERENCES university_pdf_sources(pdf_id) ON DELETE SET NULL,
    pushed_at             TIMESTAMP,
    -- Real-CRM-sync additions (migration 8b35c5b180c3), replacing the
    -- earlier name-based matching design entirely:
    crm_course_id         INTEGER,   -- the CRM's OWN stable per-record id (GET /course-detail's
                                      -- own `id`). Matching/update/removal-detection keys on THIS,
                                      -- never on (course_name, degree_level) text -- real CRM data
                                      -- confirmed the same course name can legitimately repeat for
                                      -- one university with different fees (verified: University of
                                      -- Strathclyde alone had 9 course rows under one university_id).
                                      -- NULL for source='manual' rows and any legacy CSV-imported ones.
    last_downloaded_at    TIMESTAMP, -- per-course "New"/"Updated" badge tracking. NULL = never
                                      -- downloaded ("New"). Non-NULL and older than updated_at =
                                      -- "Updated" (changed since the last download). Set by both the
                                      -- single-course PDF endpoint and the whole-university ZIP
                                      -- endpoint (either one hands the data team a fresh copy).
    -- migration dceef5764d14 (2026-09-27). WHICH real CRM university this
    -- course came from -- independent of master_university_id (which
    -- PRODUCTION university it's currently attached to; the two can
    -- disagree if a mapping was ever wrong). Real incident this fixes: an
    -- admin mapped CRM's "University of Edinburgh" to the wrong production
    -- row, and there was no reliable way to find "every course that
    -- actually came from that CRM university" afterward to clean up --
    -- only "every crm-sourced course under this production university",
    -- which could be wrong or incomplete. With this column,
    -- course_entry_import.update_mapping deletes exactly the right rows,
    -- wherever they're sitting, the moment a group's mapping is corrected
    -- to a different university -- a fresh sync/commit recreates them
    -- properly under the right one. NULL for source='manual' rows, never
    -- touched by that cleanup.
    crm_university_id     INTEGER
);
CREATE INDEX ix_course_entries_crm_course_id
    ON university_pdf_course_entries (crm_course_id) WHERE crm_course_id IS NOT NULL;
CREATE INDEX ix_course_entries_crm_university_id
    ON university_pdf_course_entries (crm_university_id) WHERE crm_university_id IS NOT NULL;

-- Persistent CRM university.id -> master_university_id mapping decisions
-- for the bulk course-import pipeline (app/services/course_entry_import.py)
-- -- migration 3b71a5aeebdb, re-keyed by f7c59e85796b (2026-09-26). A
-- manual mapping decision must survive forever, independent of any one
-- sync run, so a repeat sync never re-asks an admin a question they
-- already answered. source_key is the CRM's OWN numeric university.id,
-- stringified -- NOT a name/campus string: real CRM data confirmed
-- university.address is free text too inconsistent to group by (mix of
-- real addresses, bare city names, URLs, "TBA", "Address not provided"),
-- and multi-campus universities are NOT modelled as separate CRM ids
-- (verified: 9 different-fee courses for University of Strathclyde all
-- share one university_id) -- campus-level detail belongs on the course
-- entry itself (CourseDetails.campus), filled in by the data team, not
-- derived from CRM. master_university_id is ON DELETE SET NULL (not
-- CASCADE): if the mapped university is ever deleted, this row survives
-- as "unmapped again" rather than silently vanishing.
CREATE TABLE course_import_university_mapping (
    source_key            TEXT PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE SET NULL,
    university_name       TEXT,
    skipped                BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Chunks — source-agnostic (URL or PDF)
-- ─────────────────────────────────────────────
CREATE TABLE university_chunks (
    chunk_id              SERIAL PRIMARY KEY,   -- reused directly as the Pinecone vector id
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    source_type           VARCHAR(10) NOT NULL DEFAULT 'url',  -- url | pdf | excel
    source_url            TEXT,                  -- null if source_type = pdf
    pdf_id                VARCHAR(50) REFERENCES university_pdf_sources(pdf_id),  -- null if source_type = url;
                                                  -- the sole PDF-side identity key (supersede/cutover
                                                  -- key on this directly, exactly like source_url)
    data_type             VARCHAR(100),           -- tuition_fees | admission_criteria | accommodation | ...
                                                  -- Auto-tagging: regexes below run against the normalized
                                                  -- URL (lowercase host+path, no query params); first match
                                                  -- wins, no match = NULL (manual tagging later). Order is
                                                  -- precedence: specific categories before the generic
                                                  -- admission_criteria.
                                                  --   tuition_fees        \b(tuition|fees?|costs?)\b
                                                  --   accommodation       \b(accommodation|housing|residences?|halls?)\b
                                                  --   admission_criteria  \b(admissions?|criteria|ielts|entry[-_ ]requirements?)\b
                                                  --     ([-_ ] because URLs hyphenate/underscore what PDF headings space)
                                                  -- Keep in sync with backend/app/services/data_tagging.py.
    raw_chunked_data      TEXT NOT NULL,
    status                VARCHAR(20) DEFAULT 'staging',  -- staging | scraped | flagged
    pinecone_status       VARCHAR(20) DEFAULT 'synced',   -- synced | orphaned
    purge_failed_at       TIMESTAMP,      -- non-NULL = a Purge selected this row but its Pinecone
                                          -- delete call failed, so the vector (probably) still
                                          -- exists. Durable retry trace (roadmap §9.3): the row
                                          -- stays purgeable and the next Purge retries it; the
                                          -- stamp survives until the row is finally deleted.
    superseded_at         TIMESTAMP,      -- non-NULL = this still-staging chunk will never go live:
                                          -- either a newer scrape replaced it (set in the same
                                          -- transaction that inserts the replacement batch) or its
                                          -- source (whitelist URL / PDF) was flagged removed (set
                                          -- in the same transaction as the removal).
                                          -- Cutover promotes only staging chunks with
                                          -- superseded_at IS NULL; superseded rows await Purge.
    detected_program_tags TEXT[],         -- every program this chunk names (e.g. 'MSc Data
                                          -- Science'), free text, no controlled vocabulary --
                                          -- NULL/empty = general/university-wide content (how to
                                          -- apply, accommodation, etc.), a valid and common case,
                                          -- not an error. Populated by a per-chunk LLM
                                          -- classification call at chunking time (Sprint 8 Part B,
                                          -- backend/app/services/chunk_tagging.py) and backfilled
                                          -- for pre-existing chunks. Mirrored into the Pinecone
                                          -- vector's metadata as an array field; consumed by
                                          -- matching.py as a post-retrieval fuzzy re-rank signal,
                                          -- never as a hard Pinecone metadata filter (exact-match
                                          -- filtering would silently drop real matches whenever tag
                                          -- phrasing varies from the student's free-text request).
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Staged metadata deltas from scrape runs
-- The scrape task NEVER updates university_metadata directly; it writes one
-- row PER FIELD here (migration c4d8f26b91a3). At cutover, a field with no
-- live value (or whose proposed value already matches live) applies
-- immediately; a field with a real, different live value is held back
-- pending explicit review -- it does not block chunk promotion or any other
-- field. Human review (accept/edit/keep-current) applies a held-back field
-- live right away, not deferred to a future cutover.
-- ─────────────────────────────────────────────
CREATE TABLE university_metadata_staging (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    field_name            VARCHAR(100),     -- which university_metadata column this row proposes a value
                                            -- for. NULL only for a delta-check run that failed before
                                            -- extracting anything (error set, proposed_changes '{}') or a
                                            -- review that rejected every field (proposed_changes '{}', no
                                            -- error) -- both are historical markers, not actionable fields.
    proposed_changes      JSONB NOT NULL,   -- {"current": ..., "proposed": ...} for field_name, or {}
    model_used            VARCHAR(100),     -- LLM model id, or 'manual admin edit', or a human-override note
    error                 TEXT,             -- non-NULL = the delta-check failed after retries (e.g. LLM rate
                                            -- limit); proposed_changes is {} and the run needs a re-scrape.
                                            -- Query WHERE error IS NOT NULL for retry-needed runs.
    applied_at            TIMESTAMP,        -- non-NULL = this field's value went live (auto at cutover, or
                                            -- immediately via manual edit / an admin's keep/accept/edit
                                            -- decision on a held-back field).
    superseded_at         TIMESTAMP,        -- non-NULL = no longer actionable without being deleted: a
                                            -- newer proposal for the same field arrived, or an admin's
                                            -- manual edit / keep-current decision resolved it. Same
                                            -- pattern as university_chunks.superseded_at above.
    created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Alumni batches — one review per real student (Sprint 5 redesign).
-- One POST /alumni/bulk-upload call = one batch: every file selected in that
-- multi-select joins ONE batch_id here. alumni_staging holds the per-FILE
-- extraction (pass 2, DocumentExtraction — flat field values plus a
-- document_type classification); the pass-3 merge that produces ONE profile
-- for the Review Modal (app/services/alumni_merge.py) is an AI call that
-- weighs certificate/transcript documents as authoritative for the
-- degree-fact bundle and sop/cv/recommendation_letter documents as
-- supplementary. It runs ONCE, right after bulk_upload/add_documents
-- finishes staging every file, and is PERSISTED here (ai_merged_profile) —
-- reading a batch never re-runs it. Nothing merged is confirmed until a
-- human reviews it into confirmed_profile below.
-- A batch accepts more files via POST /alumni/{batch_id}/documents at ANY
-- review_status, including 'stored': appending to an already-reviewed or
-- stored batch resets review_status back to 'pending_review' WITHOUT
-- clearing confirmed_profile/alumni_id, so a document discovered after
-- storage amends the existing alumni_profiles row (same alumni_id, same
-- Pinecone vector id) instead of creating a duplicate.
-- ─────────────────────────────────────────────
CREATE TABLE alumni_batches (
    batch_id            VARCHAR(50) PRIMARY KEY,
    uploaded_by          VARCHAR(50) REFERENCES admin_users(user_id) ON DELETE SET NULL,
                                           -- migration f85e931e6b05 -- set once, at
                                           -- bulk_upload/bulk_upload_zip time (who STARTED
                                           -- this batch); a later add_documents() call never
                                           -- touches it. NULL for pre-existing batches and
                                           -- once the uploading account is deleted.
    review_status       VARCHAR(20) DEFAULT 'pending_review',
                                           -- pending_review | reviewed | stored
    confirmed_profile   JSONB,            -- Review Modal output over the MERGED profile;
                                           -- non-NULL = reviewed
    filename_key_hash    VARCHAR(64),     -- sha256 of the first detected email-like filename
                                           -- prefix in this batch — a consistency fingerprint
                                           -- only, never the raw email; see alumni_staging
                                           -- .filename_key_mismatch below
    has_late_append      BOOLEAN NOT NULL DEFAULT FALSE,
                                           -- TRUE once ANY POST .../documents call has appended
                                           -- to this batch after it already had documents.
                                           -- Name-sharing across documents (app/services/pii.py
                                           -- detect_names()/extra_names) only runs across files
                                           -- processed together in ONE call — raw text from an
                                           -- earlier call is gone by the time a later append
                                           -- happens, so those later files were never
                                           -- cross-checked against the earlier ones. This flag
                                           -- drives a review-modal warning telling staff to
                                           -- double-check the newly-added document(s) by hand;
                                           -- it is NOT retroactively cleared, since the gap it
                                           -- describes is permanent for this batch's history.
    alumni_id           VARCHAR(50) REFERENCES alumni_profiles(alumni_id),
                                           -- set when the final row is created (stored).
                                           -- Deliberately NO "ON DELETE" clause: Delete Alumni
                                           -- Profile (app/services/admin_actions.py) is a
                                           -- right-to-erasure hard delete, but the batch row
                                           -- itself is kept as a historical review record (no
                                           -- name/email/phone of its own — already redacted) and
                                           -- only unlinked (this column set NULL), never cascaded
                                           -- — the application does that unlinking itself, in the
                                           -- same transaction as the profile delete.
    ai_merged_profile   JSONB,            -- PERSISTED pass-3 result: chosen field values +
                                           -- per-field source document(s) + a conflicting flag
                                           -- for each (app/services/alumni_merge.py.MergedProfile).
                                           -- NULL until the first successful merge.
    ai_merge_error      TEXT,             -- non-NULL = the pass-3 AI call itself failed (rate
                                           -- limit, provider error, missing LLM key) — the batch
                                           -- still appears in review with this surfaced and
                                           -- ai_merged_profile left as the last successful merge
                                           -- (or NULL if it's never succeeded); retry via
                                           -- POST /alumni/{batch_id}/remerge.
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    reviewed_at         TIMESTAMP,
    stored_at           TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Alumni upload staging — one row per uploaded FILE (Sprint 5 redesign).
-- Raw uploaded files are NEVER stored: pass 1 (deterministic PII strip)
-- runs in memory and only the redacted text is persisted, BEFORE any LLM
-- sees the content. Pass 2 (LLM structured extraction) fills
-- extracted_profile. EVERY file included in a bulk-upload/add-documents
-- call gets a row here, always — unsupported file type, oversized file, raw
-- text-extraction failure (corrupt/unparseable PDF or DOCX), and LLM
-- structured-extraction failure all collapse into extraction_error;
-- redacted_text/extracted_profile are then NULL. doc_index is the file's
-- position within its batch (0-based, monotonic across the original
-- bulk_upload call and any later add_documents calls) — the merge's "first
-- non-null value found, in document order" rule sorts by this column, not
-- created_at (same-transaction timestamps aren't a reliable tie-break).
-- ─────────────────────────────────────────────
CREATE TABLE alumni_staging (
    upload_id             VARCHAR(50) PRIMARY KEY,
    batch_id              VARCHAR(50) NOT NULL REFERENCES alumni_batches(batch_id) ON DELETE CASCADE,
    doc_index             INT NOT NULL DEFAULT 0,
    original_filename     TEXT NOT NULL,   -- always passed through pii.redact_filename()
                                           -- first — CRM filenames can embed a student email
    filename_key_mismatch BOOLEAN NOT NULL DEFAULT FALSE,
                                           -- TRUE = this file's filename looked like it belongs
                                           -- to a different student than the batch's other
                                           -- files (see alumni_batches.filename_key_hash) —
                                           -- a warning surfaced to staff, never a hard block
    redacted_text         TEXT,            -- PII-stripped document text (pass 1 output);
                                           -- NULL if extraction never got this far
    pii_redactions        INT DEFAULT 0,   -- spans removed by pass 1 (audit trail)
    extracted_profile     JSONB,           -- pass 2 LLM output; NULL if extraction_error is set
    extraction_error      TEXT,            -- non-NULL = something went wrong for this file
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
    alumni_previous_major         VARCHAR(255) DEFAULT NULL,  -- nullable: the Review Modal has
                                                    -- no required fields — a profile is
                                                    -- saveable with any field left empty
    alumni_previous_degree_level  VARCHAR(100) DEFAULT NULL,  -- free text as stated in the
                                                    -- documents (e.g. "Diploma",
                                                    -- "Postgraduate Certificate", "MSc") — not a
                                                    -- fixed vocabulary. Part of the degree-fact
                                                    -- "bundle" (with alumni_previous_major,
                                                    -- alumni_cgpa, alumni_grade_descriptor,
                                                    -- alumni_previous_degree_completion_year
                                                    -- below) the pass-3 AI merge
                                                    -- (app/services/alumni_merge.py) always
                                                    -- resolves TOGETHER from one winning document
                                                    -- — never mixed across documents.
                                                    -- NOT the OUTCOME degree_level column above
    alumni_cgpa                   FLOAT DEFAULT NULL,  -- nullable, same reason as
                                                    -- alumni_previous_major above
    alumni_grade_descriptor       VARCHAR(255) DEFAULT NULL,  -- QUALITATIVE grade/class for the
                                                    -- SAME degree alumni_cgpa describes (e.g.
                                                    -- "First Class Honours", "Distinction") —
                                                    -- captured independently of alumni_cgpa, not
                                                    -- instead of it: a document can state either,
                                                    -- both, or neither. Part of the same bundle.
    alumni_previous_degree_completion_year INT DEFAULT NULL,  -- YEAR only (never a fabricated
                                                    -- month/day) the SAME previous degree
                                                    -- major/level/cgpa/grade_descriptor describe
                                                    -- was completed, if stated — part of the same
                                                    -- bundle as those fields, see above
    alumni_english_test_type      VARCHAR(20),  -- 'ielts' | 'pte' | 'toefl' | 'other'; a PAIR
                                                    -- with alumni_english_test_score below --
                                                    -- both null or both set, never one alone
                                                    -- (migration b7d4f19a6c53, 2026-07-27;
                                                    -- replaces the old IELTS-only
                                                    -- alumni_ielts_score column -- every
                                                    -- historical non-null value was backfilled
                                                    -- as test_type='ielts')
    alumni_english_test_score     FLOAT,  -- on the scale of the test named above -- never a
                                                    -- cross-scale conversion/equivalent
    alumni_moi_accepted           BOOLEAN DEFAULT FALSE,  -- a specific Medium-of-Instruction
                                                    -- LETTER was submitted and accepted
    alumni_english_requirement_waived BOOLEAN DEFAULT FALSE,  -- a DIFFERENT, independent fact:
                                                    -- the English-proficiency requirement was
                                                    -- waived some other way (e.g. the
                                                    -- applicant's country/institution of prior
                                                    -- education), whether or not an MOI letter
                                                    -- also exists — never conflate with
                                                    -- alumni_moi_accepted above
    alumni_work_experience_years  INT DEFAULT 0,
    alumni_publications_count     INT DEFAULT 0,
    alumni_got_scholarship        BOOLEAN DEFAULT FALSE,
    alumni_scholarship_amount     INT DEFAULT 0,
    alumni_nationality             VARCHAR(100),  -- country of origin / passport nationality
    alumni_current_residence_country VARCHAR(100),  -- where the applicant physically lives
                                                    -- RIGHT NOW (visa/CV/employment letter) —
                                                    -- nationality, current residence, and
                                                    -- alumni_original_pref_countries (below,
                                                    -- a STUDY preference) are three DIFFERENT
                                                    -- country facts, commonly three different
                                                    -- countries — never conflated
    alumni_original_pref_countries TEXT[],
    alumni_visa_rejection_history  TEXT[],
    alumni_preferred_subjects      TEXT[],  -- subjects/fields the applicant originally wanted
                                                    -- to pursue -- a PREFERENCE, never the
                                                    -- enrolled_course outcome above (migration
                                                    -- b7d4f19a6c53); merged by list-union like
                                                    -- alumni_original_pref_countries, not an AI
                                                    -- judgment call
    alumni_preferred_intakes      TEXT[],  -- intakes (e.g. 'September 2025') the applicant
                                                    -- originally preferred -- never the intake
                                                    -- outcome column above (migration b7d4f19a6c53)
    raw_success_story_text         TEXT NOT NULL,   -- AI-written from the CONFIRMED anonymized
                                                    -- profile, never from raw documents
    status                         VARCHAR(20) DEFAULT 'active',  -- active | flagged
    pinecone_status                VARCHAR(20) DEFAULT 'synced',  -- synced | orphaned: EITHER the
                                                    -- story embedding upsert failed (safe to
                                                    -- retry) OR delete_alumni_profile()'s Postgres
                                                    -- step failed after Pinecone succeeded (NOT
                                                    -- safe to retry-sync -- see
                                                    -- delete_initiated_at below, the only thing
                                                    -- distinguishing the two)
    delete_initiated_at            TIMESTAMP DEFAULT NULL,  -- non-NULL = a delete_alumni_profile()
                                                    -- call already removed this row's real
                                                    -- Pinecone vector before its Postgres step
                                                    -- failed; set ONLY by admin_actions.py's
                                                    -- _MARK_ALUMNI_PROFILE_ORPHANED, never by
                                                    -- alumni.py's _MARK_ALUMNI_ORPHANED (failed-
                                                    -- embed path) -- a retry-sync action must
                                                    -- exclude any row where this is set, or it
                                                    -- would resurrect a profile mid-deletion
                                                    -- (migration 2a3b3518eb8f)
    created_at                     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ─────────────────────────────────────────────
-- Student document-upload pipeline, Phase 1 (widget "upload documents"
-- path — see docs/roadmap.md's Sprint 6/§9.8 design notes). These are
-- LIVE prospective students, not historical alumni. Unlike alumni_profiles
-- (which never stores raw documents), student_submission_documents below
-- DOES keep the raw files — a deliberate, flagged divergence: this is a
-- student's own materials kept for counsellor review, not a third
-- party's historical record.
-- ─────────────────────────────────────────────
CREATE TABLE student_submissions (
    submission_id                  VARCHAR(50) PRIMARY KEY,

    -- document-derived (Pass 2/3 extraction+merge, reused as-is from the
    -- alumni pipeline — app/services/alumni_extraction.py,
    -- app/services/alumni_merge.py). Nullable: a document that doesn't
    -- state a field, or a failed extraction, leaves it unknown rather
    -- than fabricated.
    previous_major                 VARCHAR(255),
    previous_degree_level          VARCHAR(100),
    cgpa                            FLOAT,
    grade_descriptor                VARCHAR(255),  -- QUALITATIVE grade for the SAME
                                                    -- degree cgpa describes (e.g. "First Class
                                                    -- Honours", "Distinction") -- independent of
                                                    -- cgpa, not a fallback used only when it's
                                                    -- absent. check_minimum_threshold() requires
                                                    -- cgpa OR grade_descriptor, never both.
    english_test_type               VARCHAR(20),  -- 'ielts' | 'pte' | 'toefl' | 'other' | NULL --
                                                    -- alumni extraction now identifies the real
                                                    -- test named in a document (migration
                                                    -- b7d4f19a6c53); pre-2026-07-27 this was
                                                    -- always 'ielts' or NULL
    english_test_score               FLOAT,
    work_experience_years             FLOAT,
    publications_count                 INT,
    visa_rejection_history               TEXT[],
    previous_education_fully_english      BOOLEAN,  -- approximate mapping from
                                                    -- alumni_english_requirement_waived (an
                                                    -- extraction fact, "the requirement was
                                                    -- waived") onto this self-declaration
                                                    -- concept ("prior education was in
                                                    -- English") -- related, not identical;
                                                    -- reviewable/editable, not blindly trusted
    moi_accepted                            BOOLEAN,  -- from alumni_moi_accepted
    nationality                              VARCHAR(100),  -- country of origin / passport
                                                    -- nationality (migration e2b9a71f4c86,
                                                    -- roadmap.md 9.8 — widget collection
                                                    -- un-deferred 2026-07-28)
    current_residence_country                 VARCHAR(100),  -- where the applicant physically
                                                    -- lives right now — distinct from
                                                    -- nationality and from preferred_countries
                                                    -- (a study preference) below

    -- manually filled by the student — can never come from a document
    cgpa_scale                           FLOAT DEFAULT 4.0,  -- Phase 1 addition: Pass 2/3
                                                    -- extraction has no scale concept at all
                                                    -- (alumni_cgpa has never tracked one either) —
                                                    -- required so the range check doesn't guess
    desired_degree_level                  VARCHAR(100),  -- Phase 1 addition: never document-
                                                    -- derivable (a transcript states the PAST
                                                    -- degree, never the one being applied for)
    desired_course                          VARCHAR(255),
    budget_annual_gbp                        FLOAT,
    preferred_countries                        TEXT[],
    intake_preference                           VARCHAR(50),
    scholarship_required                        BOOLEAN,  -- migration b4f8a2d6e910: a live
                                                    -- student's stated NEED, not the alumni
                                                    -- pipeline's alumni_got_scholarship OUTCOME
                                                    -- field (different concept, no relation)
    priority                                     VARCHAR(10),  -- migration e4f7a29c831d, 2026-08-01:
                                                    -- "high"/"low", set from a mandatory yes/no
                                                    -- question in both widget flows ("Would you
                                                    -- like a counsellor to reach out to you
                                                    -- directly?") — distinct from
                                                    -- student_submission_contacts.consent_to_contact
                                                    -- (optional, upload-flow-only). NULL on
                                                    -- existing rows, treated as "low" for display.

    -- AI response — Phase 2, NOT populated by this migration/sprint
    ai_reasoning                                 TEXT,
    ai_model_used                                 VARCHAR(100),

    counsellor_verified                            BOOLEAN DEFAULT FALSE,
    created_at                                      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Phase 2: one row per AI-recommended university, once that step exists.
-- Deliberately empty after this migration/sprint — see roadmap.md §9.8.
-- A join table (not student_submissions.recommended_ids TEXT[]) so a
-- later-deleted university doesn't leave a silently dangling reference in
-- what's meant to become Stage 2 training data.
CREATE TABLE student_submission_recommendations (
    id                    SERIAL PRIMARY KEY,
    submission_id         VARCHAR(50) REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
    master_university_id  VARCHAR(50) REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    rank                  INT NOT NULL,
    UNIQUE (submission_id, master_university_id)
);

-- Phase 1 of the admin lead-visibility plan (migration c7f1a94e2b83,
-- 2026-07-31): the FULL real MatchResult (path, opening_message,
-- closing_advice, ranked_candidates incl. justification/meets_threshold/
-- alumni_id, improvement_advice), as JSONB. Deliberately separate from
-- student_submission_recommendations above (that one is "one row per
-- recommended university," a future searchable-corpus shape; this one is
-- "one row per real AI response, whole JSON blob"). Multiple rows per
-- submission_id are allowed by design -- a real re-run of /matching/search
-- (e.g. the widget's own "Try again" retry) gets its own row, never
-- overwritten.
CREATE TABLE student_submission_ai_responses (
    id             SERIAL PRIMARY KEY,
    submission_id  VARCHAR(50) NOT NULL REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
    response_json  JSONB NOT NULL,
    review_status  VARCHAR(20) DEFAULT NULL,  -- DEPRECATED (migration fb55dee2bac5,
                                               -- 2026-08-16): superseded by the real
                                               -- per-university ai_response_candidate_reviews
                                               -- table below. Kept in place, unused by any
                                               -- current code, as a rollback path -- a later,
                                               -- separate migration drops it once the new
                                               -- table has been live and trusted. Was: NULL
                                               -- (unreviewed) | approved | flagged, a single
                                               -- counsellor decision covering the WHOLE
                                               -- response (migration 9f2a6e1d4b57).
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_student_submission_ai_responses_submission_id
    ON student_submission_ai_responses (submission_id);

-- Per-university approve/flag (migration fb55dee2bac5, 2026-08-16), replacing
-- the whole-response review_status above: a counsellor's decision on ONE
-- specific university within ONE stored response. Composite-key shape
-- mirrors approved_recommendations' own (source_ai_response_id,
-- master_university_id) pattern. Absence of a row means "unreviewed" --
-- same "a real column per state, created only when the state happens"
-- convention as purge_failed_at/delete_initiated_at elsewhere, not a bare
-- NULL-able column with no row at all. sync_approved_recommendation /
-- orphan_approved_recommendations_for_ai_response (app/services/
-- approved_corpus.py) now fire per-candidate from this same action.
CREATE TABLE ai_response_candidate_reviews (
    ai_response_id        INT NOT NULL REFERENCES student_submission_ai_responses(id) ON DELETE CASCADE,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    review_status         VARCHAR(20) NOT NULL,  -- approved | flagged only -- no row = unreviewed
    reviewed_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ai_response_id, master_university_id)
);

-- Counsellor-facing PII, 1:1 with student_submissions
CREATE TABLE student_submission_contacts (
    submission_id       VARCHAR(50) PRIMARY KEY REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
    name                 VARCHAR(255) NOT NULL,
    email                 VARCHAR(255) NOT NULL,
    phone                  VARCHAR(30) NOT NULL,
    consent_to_contact      BOOLEAN DEFAULT FALSE,  -- true raises counsellor follow-up
                                                    -- priority; false does NOT block storage or
                                                    -- contact, just lower priority — explicit
                                                    -- decision, never a storage gate
    created_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Raw uploaded documents, 1:many. Reuses the SAME storage abstraction as
-- university_pdf_sources (local:// dev, spaces:// prod —
-- app/services/pdf_sources.py's save_pdf/load_pdf_bytes).
CREATE TABLE student_submission_documents (
    document_id         VARCHAR(50) PRIMARY KEY,
    submission_id        VARCHAR(50) REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
    original_filename     TEXT NOT NULL,
    storage_path           TEXT NOT NULL,
    document_type            VARCHAR(30),  -- certificate | transcript | sop | cv |
                                                    -- recommendation_letter | other | NULL
                                                    -- (extraction failed for this file, so it
                                                    -- was never classified)
    extraction_error          TEXT,  -- non-NULL = Pass 2 failed for this specific file; the
                                                    -- file is still kept for a human to read
    uploaded_at                 TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    file_size_bytes           INTEGER  -- migration b3d9f27a5e61 (2026-08-06): populated at
                                                    -- upload time via len(data), already in scope;
                                                    -- NULL for documents uploaded before this
                                                    -- migration -- deliberately not backfilled
);

-- 3rd matching tier corpus (migration b6f3e08c9a17, §9.15 picked up once
-- real approved rows existed): shaped like alumni_profiles closely enough
-- to reuse matching.py's existing alumni-side hard-filter/closeness-check
-- code paths -- NOT student_submission_recommendations above (a different,
-- still-unbuilt mechanism). One row per (approved ai_response, one of its
-- ranked_candidates' universities) -- review_status is set on the WHOLE
-- response, not per-candidate, so one approval can seed several real
-- precedents. cgpa_percentage is pre-normalized at write time using the
-- SOURCE student's own real, known cgpa_scale -- unlike alumni_cgpa (no
-- stored scale at all), no scale-inference guess is needed here.
CREATE TABLE approved_recommendations (
    id                          VARCHAR(50) PRIMARY KEY,
    source_ai_response_id       INTEGER NOT NULL
        REFERENCES student_submission_ai_responses(id) ON DELETE CASCADE,
    submission_id                VARCHAR(50) NOT NULL
        REFERENCES student_submissions(submission_id) ON DELETE CASCADE,
    master_university_id             VARCHAR(50) NOT NULL
        REFERENCES university_metadata(master_university_id),
    previous_major              VARCHAR(255),
    previous_degree_level       VARCHAR(100),
    cgpa_percentage             FLOAT,
    grade_descriptor            VARCHAR(255),
    english_test_type           VARCHAR(20),
    english_test_score          FLOAT,
    nationality                 VARCHAR(100),
    current_residence_country   VARCHAR(100),
    pinecone_status             VARCHAR(20) DEFAULT 'synced',  -- synced | orphaned, same convention
                                                                -- as alumni_profiles
    created_at                  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_ai_response_id, master_university_id)
);
CREATE INDEX idx_approved_recommendations_pinecone_status ON approved_recommendations (pinecone_status);
CREATE INDEX idx_approved_recommendations_master_university_id ON approved_recommendations (master_university_id);

-- Admin RBAC (migration 87f986ff1b35, 2026-08-03): real per-user auth for the
-- admin panel's own routes (universities.py, pdfs.py, alumni.py,
-- admin_submissions_router), replacing the shared-secret gate there. The
-- CRM's own routes (crm_router, submissions_router — see docs/crm-integration.md)
-- are untouched, still shared-secret-only — a separate system, not replaced.
-- Permission granularity is resource:action (e.g. "universities:write",
-- "leads:review"), not per-route and not a single wildcard. Seeded with one
-- 'admin' role holding all 7 real permission keys; a future role (e.g.
-- 'counsellor') is just a new admin_roles row + a subset of these same keys
-- in admin_role_permissions, no schema change needed. No admin_users row is
-- ever seeded by a migration — the first real account is a deliberate manual
-- step (backend/scripts/create_admin_user.py, see DEPLOY.md).
CREATE TABLE admin_roles (
    role_id       VARCHAR(50) PRIMARY KEY,
    display_name  VARCHAR(100) NOT NULL,
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE admin_role_permissions (
    role_id         VARCHAR(50) NOT NULL REFERENCES admin_roles(role_id) ON DELETE CASCADE,
    permission_key  VARCHAR(100) NOT NULL,
    PRIMARY KEY (role_id, permission_key)
);
CREATE TABLE admin_users (
    user_id         VARCHAR(50) PRIMARY KEY,
    email           VARCHAR(255) UNIQUE NOT NULL,
    password_hash   VARCHAR(255) NOT NULL,
    role_id         VARCHAR(50) NOT NULL REFERENCES admin_roles(role_id),
    is_active       BOOLEAN DEFAULT TRUE,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login_at   TIMESTAMP
);

-- Team Activity feature (migration 4f718707f014). One row per (user, day),
-- active_seconds accumulated via a single atomic UPSERT per heartbeat --
-- never one row per heartbeat/request, so growth is bounded by users x
-- days, not request volume. Real-time "who's online now, on what page" is
-- Redis-only (short-TTL key), never persisted here.
CREATE TABLE admin_daily_activity (
    user_id         VARCHAR(50) NOT NULL REFERENCES admin_users(user_id) ON DELETE CASCADE,
    activity_date   DATE NOT NULL,
    active_seconds  INTEGER NOT NULL DEFAULT 0,
    last_seen_at    TIMESTAMP NOT NULL,
    PRIMARY KEY (user_id, activity_date)
);

-- One row per real write action (course entry added/edited/deleted, PDF
-- uploaded, etc) -- deliberately NOT page views/reads, so this stays small
-- and high-signal. Survives deletion of the entity it describes (e.g. a
-- deleted course entry), since the log row is independent of that row's
-- own lifecycle.
CREATE TABLE admin_action_log (
    id            SERIAL PRIMARY KEY,
    user_id       VARCHAR(50) NOT NULL REFERENCES admin_users(user_id) ON DELETE CASCADE,
    action        VARCHAR(50) NOT NULL,
    entity_type   VARCHAR(50),
    entity_id     TEXT,
    detail        TEXT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX ix_admin_action_log_user_created ON admin_action_log (user_id, created_at);

-- One row per scrape_university Celery run (migration 5124349c4d23). Written
-- by app.services.scraping.run_scrape at each of its own four stage
-- boundaries (fetch_pages, chunk_and_tag, pinecone_upsert, delta_check) via
-- app.services.scrape_progress. current_stages gives live "which stage(s)
-- a running scrape is on right now" -- a JSONB list, not a single column,
-- since migration d6f72a05d253 made chunk_and_tag and delta_check run
-- concurrently (delta_check depends on neither chunks nor the Pinecone
-- upsert, only on already-fetched source content), so more than one stage
-- can genuinely be in flight at once. stages (one completed-stage object
-- appended per finished stage) gives the per-stage duration breakdown for
-- diagnosing a run after it's already finished.
CREATE TABLE scrape_run_log (
    id                        BIGSERIAL PRIMARY KEY,
    task_id                   VARCHAR(64) NOT NULL UNIQUE,
    master_university_id      VARCHAR(50) NOT NULL
                               REFERENCES university_metadata(master_university_id)
                               ON DELETE CASCADE,
    scrape_type               VARCHAR(20) NOT NULL DEFAULT 'full',
    status                    VARCHAR(20) NOT NULL DEFAULT 'running',
    started_at                TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at               TIMESTAMP,
    current_stages            JSONB NOT NULL DEFAULT '[]'::jsonb,
    stages                    JSONB NOT NULL DEFAULT '[]'::jsonb,
    error                     TEXT,
    result                    JSONB
);
CREATE INDEX ix_scrape_run_log_university_started
ON scrape_run_log (master_university_id, started_at DESC);


-- ─────────────────────────────────────────────
-- Intake-based course catalog (migration a0b2426d0b29, 2026-12-05; ADR:
-- docs/adr-intake-based-courses.md). ADDITIVE -- the legacy
-- university_pdf_course_entries model above is untouched until the last
-- phase retires it. Matching never reads these tables (verified: matching*.py
-- has no reference); a course only reaches students through chunks, and only
-- after a manual cutover.
-- ─────────────────────────────────────────────
CREATE TABLE course (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    course_name           TEXT NOT NULL,
    degree_level          VARCHAR(100) NOT NULL,
    campus                VARCHAR(255) NOT NULL DEFAULT '',
    study_mode            VARCHAR(100) NOT NULL DEFAULT '',
    duration              VARCHAR(255) NOT NULL DEFAULT '',
    identity_key          TEXT NOT NULL,   -- normalized name|degree|campus|study_mode
                                           -- (courses.build_identity_key): lowercase, '&'->'and',
                                           -- punctuation/whitespace-insensitive. Campus + study mode
                                           -- are IN the key (real data: Strathclyde had 9 same-name
                                           -- courses with different fees under one university).
    ai_created            BOOLEAN NOT NULL DEFAULT FALSE,
    needs_review          BOOLEAN NOT NULL DEFAULT FALSE,  -- AI-created, not yet looked at; cleared on edit.
                                                           -- NOT an approval gate (ADR decision 4).
    created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_course_identity UNIQUE (master_university_id, identity_key)
);

-- The unit of data AND of refresh. status is active | inactive -- deliberately
-- NOT the chunk vocabulary (staging | scraped | flagged). Reactivation requires
-- a history row newer than inactive_at (data refreshed/edited since).
CREATE TABLE course_intake (
    id                     SERIAL PRIMARY KEY,
    course_id              INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
    intake_month           SMALLINT CHECK (intake_month BETWEEN 1 AND 12),   -- a month intake ...
    intake_term            VARCHAR(10) CHECK (intake_term IN ('fall', 'winter', 'spring', 'summer')),  -- ... or a term intake (migration f1a6d3c8e2b4): exactly one of the two
    intake_year            SMALLINT NOT NULL CHECK (intake_year BETWEEN 2000 AND 2100),
    status                 VARCHAR(20) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
    inactive_reason        TEXT,
    inactive_at            TIMESTAMP,
    data                   JSONB NOT NULL DEFAULT '{}'::jsonb,   -- courses.IntakeData: narrative-first
                                                                 -- (one english_requirement paragraph, one
                                                                 -- fees paragraph, ...); NULL = not stated
    field_provenance       JSONB NOT NULL DEFAULT '{}'::jsonb,   -- {field: {source: manual|scrape|paste, at, locked}}
                                                                 -- a manual edit locks the field against scrape
    pushed_pdf_source_id   VARCHAR(50) REFERENCES university_pdf_sources(pdf_id) ON DELETE SET NULL,
                                                                 -- ONE pdf_source per intake: this is what makes
                                                                 -- scrape/cutover replace exactly this intake's
                                                                 -- chunks (cutover is already per-source). Re-push
                                                                 -- replaces content under the SAME pdf_id so live
                                                                 -- chunks stay live until the manual cutover.
    pushed_at              TIMESTAMP,
    last_refreshed_at      TIMESTAMP,
    last_refresh_state     VARCHAR(30),
    last_refresh_error     TEXT,
    created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_course_intake_month_or_term CHECK (num_nonnulls(intake_month, intake_term) = 1)
);
CREATE UNIQUE INDEX uq_course_intake ON course_intake
    (course_id, COALESCE(intake_month, 0), COALESCE(intake_term, ''), intake_year);

-- Every URL a course's data came from (many courses <-> many pages).
CREATE TABLE course_source (
    id               SERIAL PRIMARY KEY,
    course_id        INTEGER NOT NULL REFERENCES course(id) ON DELETE CASCADE,
    intake_id        INTEGER REFERENCES course_intake(id) ON DELETE CASCADE,  -- NULL = course-level page
    url              TEXT NOT NULL,
    normalized_url   TEXT NOT NULL,
    role             VARCHAR(30) NOT NULL DEFAULT 'course_page',
    state            VARCHAR(20) NOT NULL DEFAULT 'ok' CHECK (state IN ('ok', 'thin', 'pasted', 'gone')),
    content_hash     VARCHAR(64),
    pasted_text      TEXT,          -- admin-pasted page text when the fetch came back thin
    pasted_at        TIMESTAMP,     -- a paste is stale by definition; never silently reused by a later run
    last_fetch_error TEXT,
    first_seen_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_course_source UNIQUE (course_id, normalized_url)
);

CREATE TABLE course_intake_history (
    id          SERIAL PRIMARY KEY,
    intake_id   INTEGER NOT NULL REFERENCES course_intake(id) ON DELETE CASCADE,
    changed_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    source      VARCHAR(20) NOT NULL,      -- manual | scrape | paste
    actor       VARCHAR(100),
    diff        JSONB NOT NULL             -- {"fields": {name: {old, new}}} | {"status": {old, new}} | {"created": true, ...}
);
CREATE INDEX ix_course_intake_history_intake ON course_intake_history (intake_id, changed_at DESC);


-- ─────────────────────────────────────────────
-- Intake-based courses, phases 4b/5 (migration b7d41c9e5a02; ADR docs/adr-intake-based-courses.md)
-- ─────────────────────────────────────────────

-- One row per URL sitemap discovery ever saw. `gone` = no longer in the sitemap (flagged, never deleted).
CREATE TABLE discovered_url (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    url                   TEXT NOT NULL,
    normalized_url        TEXT NOT NULL,
    category              VARCHAR(30) NOT NULL DEFAULT 'other',  -- AI, from the URL text only
    course_name_hint      TEXT,
    lastmod               VARCHAR(40),
    content_hash          VARCHAR(64),
    state                 VARCHAR(20) NOT NULL DEFAULT 'new' CHECK (state IN ('new', 'accepted', 'ignored', 'gone')),
    last_ingested_at      TIMESTAMP,
    first_seen_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_discovered_url UNIQUE (master_university_id, normalized_url)
);
CREATE INDEX ix_discovered_url_university_state ON discovered_url (master_university_id, state, category);

-- One durable refresh/ingest job per university. The checkpoint is refresh_run_item, not Celery memory.
CREATE TABLE refresh_run (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    status                VARCHAR(30) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'paused', 'completed', 'completed_with_errors', 'cancelled')),
    pause_reason          TEXT,                     -- e.g. AI quota exhausted
    mode                  VARCHAR(20) NOT NULL DEFAULT 'refresh' CHECK (mode IN ('refresh', 'ingest')),
    scope                 JSONB NOT NULL DEFAULT '{}'::jsonb,   -- {"intake_ids": [...]} or {} = whole university
    result                JSONB NOT NULL DEFAULT '{}'::jsonb,   -- pdf_ids pushed, scrape state/task id
    task_id               VARCHAR(100),
    created_by            VARCHAR(100),
    created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at            TIMESTAMP,
    finished_at           TIMESTAMP,
    updated_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX ix_refresh_run_university ON refresh_run (master_university_id, created_at DESC);

-- One PAGE in a run (a page can describe several courses/intakes; the paste box is per URL).
CREATE TABLE refresh_run_item (
    id             SERIAL PRIMARY KEY,
    run_id         INTEGER NOT NULL REFERENCES refresh_run(id) ON DELETE CASCADE,
    url            TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    position       INTEGER NOT NULL,
    state          VARCHAR(20) NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'running', 'done', 'skipped', 'needs_paste')),
    error_class    VARCHAR(30),      -- thin | blocked | gone | fetch_error | extraction_failed | unexpected
    error_detail   TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    result         JSONB NOT NULL DEFAULT '{}'::jsonb,
    started_at     TIMESTAMP,
    finished_at    TIMESTAMP,
    CONSTRAINT uq_refresh_run_item UNIQUE (run_id, normalized_url)
);
CREATE INDEX ix_refresh_run_item_run ON refresh_run_item (run_id, state, position);

-- Official website (root domain) used ONLY as the starting point of course-page discovery.
-- Not a whitelist row on purpose: whitelist links are scraped, a root domain must never be.
-- (migration d4b7f2a91c58)
ALTER TABLE university_metadata ADD COLUMN official_website TEXT;


-- Facts read from a university's general pages (fees, scholarships, accommodation, admissions),
-- joined into course intakes by services/general_info.py. Derived data: a page's rows are
-- replaced each time the page is read again. attached = FALSE means the page named a course
-- we could not match, so it is shown for review and never used. (migration e5c8a1f3b9d2)
CREATE TABLE general_fact (
    id                    SERIAL PRIMARY KEY,
    master_university_id  VARCHAR(50) NOT NULL REFERENCES university_metadata(master_university_id) ON DELETE CASCADE,
    url                   TEXT NOT NULL,
    normalized_url        TEXT NOT NULL,
    field                 VARCHAR(40) NOT NULL,          -- an IntakeData field name
    content               JSONB NOT NULL,                -- {text} or {name, amount, eligibility, deadline}
    quote                 TEXT NOT NULL,                 -- words on the page that support it
    degree                VARCHAR(20) NOT NULL DEFAULT 'any',  -- any | undergraduate | postgraduate
    intake_month          SMALLINT,                      -- NULL = every intake
    intake_year           SMALLINT,
    course_ids            JSONB NOT NULL DEFAULT '[]'::jsonb,  -- empty = not limited to named courses
    attached              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX ix_general_fact_page ON general_fact (master_university_id, normalized_url);
