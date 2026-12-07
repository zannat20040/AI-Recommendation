import { z } from "zod";
import { request } from "./client";

// Two parallel sets of these schemas, deliberately: this "read" set only
// enforces what the backend Pydantic models actually enforce (max_length,
// intakes non-empty) -- for parsing entries the SERVER already has,
// including bulk-imported ones that legitimately have blank study_mode/
// campus/academic/etc. (course_entry_import.py's build_fields: those
// fields are optional in the real CSV/CRM data, left "" on purpose, see
// that module's docstring). The FORM's own required-field UX for a human
// filling this in by hand lives in the *Form suffixed schemas below --
// conflating the two crashed the course-entries list page the moment a
// bulk-imported row with a blank study_mode came back from GET (real bug,
// fixed 2026-09-17): request()'s schema.parse() throws on the whole
// response, not just the one offending row.
export const CourseDetailsSchema = z.object({
  course_name: z.string().max(255),
  degree_level: z.string().max(100),
  duration: z.string().max(255),
  intakes: z.array(z.string()).min(1, "At least one intake is required"),
  study_mode: z.string().max(100),
  campus: z.string().max(255),
  programme_period: z.string().max(255),
});

export const EntryRequirementsSchema = z.object({
  academic: z.string().max(1000),
  english_test_type: z.string().max(20).nullable(),
  english_min_score: z.number().nullable(),
  english_notes: z.string().max(500).nullable(),
  country_specific_requirements: z.string().max(2000).nullable(),
  required_documents: z.array(z.string()),
  additional_requirements: z.string().max(2000).nullable(),
});

export const ScholarshipSchema = z.object({
  name: z.string().max(255),
  eligibility: z.string().max(2000),
  amount: z.string().max(255),
  deadline: z.string().nullable(), // ISO date (YYYY-MM-DD) or null
});

export const FeesSchema = z.object({
  tuition_annual_gbp: z.number().int().min(0, "Tuition fee can't be negative"),
  deposit_amount_gbp: z.number().int().min(0, "Deposit amount can't be negative").nullable(),
  deposit_notes: z.string().max(500).nullable(),
});

// Strict, form-submit-time-only versions -- CourseEntryForm.tsx is the
// ONLY consumer (safeParse before submit). Real required-field UX for a
// human manually filling this in; never used to parse a server response.
export const CourseDetailsFormSchema = z.object({
  course_name: z.string().trim().min(1, "Course name is required").max(255),
  degree_level: z.string().trim().min(1, "Degree level is required").max(100),
  duration: z.string().trim().min(1, "Duration is required").max(255),
  intakes: z.array(z.string().trim().min(1)).min(1, "At least one intake is required"),
  study_mode: z.string().trim().min(1, "Study mode is required").max(100),
  campus: z.string().trim().min(1, "Campus is required").max(255),
  // Not required (unlike the other CourseDetails fields) -- two real
  // course entries already existed before this field was added, with no
  // value for it at all; requiring it here would block editing them
  // until someone backfills a value neither the reference format nor
  // this schema actually demands.
  programme_period: z.string().trim().max(255),
});

export const EntryRequirementsFormSchema = z.object({
  academic: z.string().trim().min(1, "Academic requirement is required").max(1000),
  english_test_type: z.string().max(20).nullable(),
  english_min_score: z.number().nullable(),
  english_notes: z.string().max(500).nullable(),
  country_specific_requirements: z.string().max(2000).nullable(),
  required_documents: z.array(z.string()),
  additional_requirements: z.string().max(2000).nullable(),
});

export const ScholarshipFormSchema = z.object({
  name: z.string().trim().min(1, "Scholarship name is required").max(255),
  eligibility: z.string().trim().min(1, "Eligibility is required").max(2000),
  amount: z.string().trim().min(1, "Amount is required").max(255),
  deadline: z.string().nullable(), // ISO date (YYYY-MM-DD) or null
});

export const AccommodationSchema = z.object({
  university_accommodation: z.string().max(2000).nullable(),
  private_accommodation: z.string().max(2000).nullable(),
});

export const ImportantDatesSchema = z.object({
  application_deadline: z.string().nullable(),
  scholarship_deadline: z.string().nullable(),
  deposit_deadline: z.string().nullable(),
  cas_deadline: z.string().nullable(),
});

export const EnrolmentSchema = z.object({
  induction_date: z.string().nullable(),
  course_start_date: z.string().nullable(),
  latest_arrival_date: z.string().nullable(),
});

export const CourseEntryFieldsSchema = z.object({
  course_details: CourseDetailsSchema,
  entry_requirements: EntryRequirementsSchema,
  fees: FeesSchema,
  scholarships: z.array(ScholarshipSchema),
  // Explicit "reviewed, genuinely none" confirmation -- distinct from an
  // empty scholarships list, which alone just means "not entered yet"
  // (see compute_course_fill_percentage). Manual-only: a CRM sync never
  // sets this true.
  no_scholarship: z.boolean(),
  accommodation: AccommodationSchema,
  important_dates: ImportantDatesSchema,
  enrolment: EnrolmentSchema,
});
export type CourseEntryFields = z.infer<typeof CourseEntryFieldsSchema>;

// Form-submit-time-only -- see CourseDetailsFormSchema's comment above.
export const CourseEntryFieldsFormSchema = z.object({
  course_details: CourseDetailsFormSchema,
  entry_requirements: EntryRequirementsFormSchema,
  fees: FeesSchema,
  scholarships: z.array(ScholarshipFormSchema),
  no_scholarship: z.boolean(),
  accommodation: AccommodationSchema,
  important_dates: ImportantDatesSchema,
  enrolment: EnrolmentSchema,
});

export const CourseEntrySchema = z.object({
  id: z.number(),
  master_university_id: z.string(),
  course_name: z.string(),
  degree_level: z.string(),
  fields: CourseEntryFieldsSchema,
  created_at: z.string(),
  updated_at: z.string(),
  // CRM-sync pipeline fields -- source distinguishes a bulk-imported row
  // (real CRM sync) from one built by hand via this form; only 'crm' rows
  // are ever eligible for pending_removal (a sync no longer listed it).
  // pushed_pdf_source_id/pushed_at track the scrape-pipeline push state.
  source: z.enum(["manual", "crm"]),
  crm_last_seen_at: z.string().nullable(),
  pending_removal: z.boolean(),
  pushed_pdf_source_id: z.string().nullable(),
  pushed_at: z.string().nullable(),
  // Real CRM course-detail record's own id (null for manually-created
  // rows) + New/Updated badge fields (2026-09-26 design): last_downloaded_at
  // is null until this course's PDF (or the whole-university ZIP) has
  // been downloaded at least once; `badge` is computed server-side from
  // it + updated_at, never recomputed client-side (timezone-safe).
  crm_course_id: z.number().nullable(),
  last_downloaded_at: z.string().nullable(),
  badge: z.enum(["new", "updated"]).nullable(),
});
export type CourseEntry = z.infer<typeof CourseEntrySchema>;

export const CoursePdfStatusValueSchema = z.enum(["pending", "partially_complete", "complete"]);
export type CoursePdfStatusValue = z.infer<typeof CoursePdfStatusValueSchema>;

// true when this delete also flagged a pushed pdf_source removed (flag-only,
// per CLAUDE.md's non-negotiable Pinecone-before-Postgres/flag-then-Purge
// rule) -- callers use this to decide whether a follow-up Purge is needed
// for the content to actually disappear from the university detail page.
export const DeleteCourseEntryResponseSchema = z.object({
  pdf_source_flagged: z.boolean(),
});
export type DeleteCourseEntryResponse = z.infer<typeof DeleteCourseEntryResponseSchema>;

// Minimal id+name pair for the standalone /course-entries picker page --
// deliberately not UniversitySummarySchema (gated on universities:read,
// carries chunk/pending-field counts a course-entries-only role shouldn't
// need or see).
export const UniversityOptionSchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  course_pdf_status: CoursePdfStatusValueSchema,
  course_entry_count: z.number().int(),
  // Live count of courses whose badge is "new" (never pushed to scrape) --
  // drives the "(N new courses added)" university-level badge; decrements
  // per course as each is individually pushed, not cleared all at once by
  // merely viewing the page.
  new_course_count: z.number().int(),
  // Average compute_course_fill_percentage across this university's course
  // entries -- 0 when it has none.
  course_fill_percent: z.number().int(),
});
export type UniversityOption = z.infer<typeof UniversityOptionSchema>;

const CourseEntryPageSchema = z.object({
  items: z.array(CourseEntrySchema),
  total: z.number().int(),
  total_all: z.number().int(),
  page: z.number().int(),
  total_pages: z.number().int(),
  matching_ids: z.array(z.number().int()),
});
export type CourseEntryPage = z.infer<typeof CourseEntryPageSchema>;

export const courseEntriesApi = {
  listUniversitiesForCourseEntries: () =>
    request(z.array(UniversityOptionSchema), `/course-entries`),
  listCourseEntries: (id: string) =>
    request(z.array(CourseEntrySchema), `/universities/${id}/course-entries`),
  // One page of courses, searched by the server -- what the course list page uses.
  listCourseEntriesPage: (id: string, q: { page: number; pageSize: number; search: string }) => {
    const params = new URLSearchParams({
      page: String(q.page),
      page_size: String(q.pageSize),
      search: q.search,
    });
    return request(CourseEntryPageSchema, `/universities/${id}/course-entries/page?${params.toString()}`);
  },
  getCourseEntry: (id: string, entryId: number) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries/${entryId}`),
  createCourseEntry: (id: string, fields: CourseEntryFields) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries`, {
      method: "POST",
      body: JSON.stringify(fields),
    }),
  updateCourseEntry: (id: string, entryId: number, fields: CourseEntryFields) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries/${entryId}`, {
      method: "PUT",
      body: JSON.stringify(fields),
    }),
  // Real hard delete -- confirmed design, no chunk/Pinecone cascade exists
  // for this table, so (unlike removePdf/removeUrl) there's no Restore.
  // If this course was pushed to the scrape pipeline, the backend also
  // flags (never hard-deletes, see CLAUDE.md's non-negotiable Pinecone
  // rule) that pdf_source removed -- pdf_source_flagged tells the caller
  // whether a follow-up Purge is needed for the "no trace left" guarantee.
  deleteCourseEntry: (id: string, entryId: number) =>
    request(DeleteCourseEntryResponseSchema, `/universities/${id}/course-entries/${entryId}`, {
      method: "DELETE",
    }),
  // Renders this course's PDF fresh and pushes it into the scrape/chunk
  // pipeline, auto-superseding whatever it was last pushed as (no manual
  // download + re-upload round trip, and no risk of a stale duplicate).
  pushCourseToScrape: (id: string, entryId: number) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries/${entryId}/push-to-scrape`, {
      method: "POST",
    }),
  listPendingRemoval: (id: string) =>
    request(z.array(CourseEntrySchema), `/universities/${id}/course-entries/pending-removal`),
  dismissRemoval: (id: string, entryId: number) =>
    request(CourseEntrySchema, `/universities/${id}/course-entries/${entryId}/dismiss-removal`, {
      method: "POST",
    }),
};
