import { z } from "zod";

// Thrown for every non-2xx response. `reasons` is populated only when the
// backend's `detail` is a structured {reasons, message} object (e.g. the
// alumni required-field gate) — a fallback display path for the rare case
// where a frontend-side gate was bypassed or disagrees with the backend.
//
// `taskId`/`elapsedSeconds` are populated only for a scrape/cutover lock
// conflict (409) — real fix (2026-08-05) for a bare "already running" 409
// giving zero indication of whether the in-flight run just started or has
// been going for 25 minutes. `taskId` lets the caller poll getTaskStatus for
// real live resolution instead of leaving the user at a dead-end error.
export class ApiError extends Error {
  reasons?: string[];
  taskId?: string | null;
  elapsedSeconds?: number | null;
  constructor(
    message: string,
    reasons?: string[],
    lockConflict?: { taskId: string | null; elapsedSeconds: number | null },
  ) {
    super(message);
    this.reasons = reasons;
    this.taskId = lockConflict?.taskId;
    this.elapsedSeconds = lockConflict?.elapsedSeconds;
  }
}

export const ChunkCountsSchema = z.object({
  staging: z.number(),
  scraped: z.number(),
  flagged: z.number(),
  superseded: z.number(),
  orphaned: z.number(),
  purge_failed: z.number(), // stamped purge_failed_at — purge retry pending
});

export const UniversitySummarySchema = z.object({
  master_university_id: z.string(),
  university_name: z.string(),
  country: z.string().nullable(),
  last_updated: z.string(),
  active_urls: z.number(),
  removed_urls: z.number(),
  urls_with_errors: z.number(),
  active_pdfs: z.number(),
  chunks: ChunkCountsSchema,
  pending_field_count: z.number(),
  delta_check_failed: z.boolean(),
});
export type UniversitySummary = z.infer<typeof UniversitySummarySchema>;

export const WhitelistUrlRowSchema = z.object({
  id: z.number(),
  url: z.string(),
  status: z.string(),
  last_scrape_error: z.string().nullable(),
  added_at: z.string(),
});
export type WhitelistUrlRow = z.infer<typeof WhitelistUrlRowSchema>;

export const PdfSectionRowSchema = z.object({
  id: z.number(),
  section_index: z.number(),
  heading: z.string().nullable(),
  data_type: z.string().nullable(),
  status: z.string(),
});
export type PdfSectionRow = z.infer<typeof PdfSectionRowSchema>;

export const PdfRowSchema = z.object({
  pdf_id: z.string(),
  original_filename: z.string(),
  status: z.string(),
  uploaded_at: z.string(),
  sections: z.array(PdfSectionRowSchema),
});
export type PdfRow = z.infer<typeof PdfRowSchema>;

// One pending field-row awaiting an explicit keep/accept/edit decision --
// "new" (current === null) or "conflict" (a real live value being challenged).
export const PendingDeltaFieldSchema = z.object({
  id: z.number(),
  field_name: z.string(),
  current: z.unknown(),
  proposed: z.unknown(),
  model_used: z.string().nullable(),
  created_at: z.string(),
});
export type PendingDeltaField = z.infer<typeof PendingDeltaFieldSchema>;

export const ResolvedFieldSchema = z.object({
  field_row_id: z.number(),
  field_name: z.string(),
  action: z.enum(["keep", "accept", "edit"]),
  applied_value: z.unknown().nullable(),
});
export type ResolvedField = z.infer<typeof ResolvedFieldSchema>;

export const UniversityMetadataSchema = z
  .object({
    master_university_id: z.string(),
    university_name: z.string(),
    country: z.string().nullable(),
    // scraped | excel_import -- drives the "Remove Excel data" button's
    // visibility on the detail page (alongside excel_chunks_live below).
    data_source: z.string(),
    min_ielts_required: z.number().nullable(),
    min_pte_required: z.number().nullable(),
    min_ielts_equivalent_required: z.number().nullable(),
    min_cgpa_required: z.number().nullable(),
    max_study_gap_years: z.number().nullable(),
    moi_allowed: z.boolean().nullable(),
    ielts_equivalent_allowed: z.boolean().nullable(),
    scholarship_available: z.boolean().nullable(),
    average_tuition_fee_annual_gbp: z.number().nullable(),
    average_living_cost_annual_gbp: z.number().nullable(),
    available_intakes: z.array(z.string()).nullable(),
    available_degrees: z.array(z.string()).nullable(),
    apply_url: z.string().nullable(),
    last_updated: z.string(),
  })
  .passthrough();
export type UniversityMetadata = z.infer<typeof UniversityMetadataSchema>;

export const UniversityDetailSchema = z.object({
  metadata: UniversityMetadataSchema,
  whitelist: z.array(WhitelistUrlRowSchema),
  pdfs: z.array(PdfRowSchema),
  chunks: ChunkCountsSchema,
  pending_delta_fields: z.array(PendingDeltaFieldSchema),
  latest_delta_check_error: z.string().nullable(),
  // real, currently-live source_type='excel' chunk count -- see
  // UniversityMetadata.data_source's own comment
  excel_chunks_live: z.number(),
});
export type UniversityDetail = z.infer<typeof UniversityDetailSchema>;

export const DiscoveredLinkSchema = z.object({
  url: z.string(),
  normalized_url: z.string(),
  suggested_data_type: z.string().nullable(),
  already_whitelisted: z.boolean(),
});
export type DiscoveredLink = z.infer<typeof DiscoveredLinkSchema>;

export const StaleWhitelistedLinkSchema = z.object({
  id: z.number(),
  url: z.string(),
  normalized_url: z.string(),
  reason: z.string(), // probe evidence: "HTTP 404" / "unreachable: ..."
});
export type StaleWhitelistedLink = z.infer<typeof StaleWhitelistedLinkSchema>;

export const DiscoverResponseSchema = z.object({
  links: z.array(DiscoveredLinkSchema),
  // whitelisted URLs missing from the fresh scan (unfiltered scans only)
  stale_whitelisted: z.array(StaleWhitelistedLinkSchema),
});
export type DiscoverResponse = z.infer<typeof DiscoverResponseSchema>;

export type ScrapeSelection = {
  url_ids?: number[];
  section_ids?: number[];
};

// Scrape/Cutover are enqueued Celery tasks -- these are just the enqueue
// acknowledgement (task_id to poll via getTaskStatus), never the real result.
export const ScrapeEnqueueResponseSchema = z.object({
  task_id: z.string(),
  master_university_id: z.string(),
  stale_lock_takeover: z.boolean(),
});
export type ScrapeEnqueueResponse = z.infer<typeof ScrapeEnqueueResponseSchema>;

export const CutoverEnqueueResponseSchema = z.object({
  task_id: z.string(),
  master_university_id: z.string(),
  stale_lock_takeover: z.boolean(),
});
export type CutoverEnqueueResponse = z.infer<typeof CutoverEnqueueResponseSchema>;

// Mirrors backend app/services/admin_actions.py's PurgeReport exactly.
// Purge is synchronous -- this IS the real, final result, not an enqueue ack.
export const PurgeReportSchema = z.object({
  master_university_id: z.string(),
  vectors_deleted: z.number(),
  chunks_deleted: z.number(),
  urls_deleted: z.number(),
  sections_deleted: z.number(),
  pdfs_deleted: z.number(),
  files_deleted: z.number(),
  orphaned_marked: z.number(),
  purge_failed_marked: z.number(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type PurgeReport = z.infer<typeof PurgeReportSchema>;

// Mirrors backend app/services/cutover.py's CutoverReport exactly -- the
// real payload a cutover_university Celery task returns on success.
export const CutoverReportSchema = z.object({
  master_university_id: z.string(),
  completeness_passed: z.boolean(),
  issues: z.array(z.object({ kind: z.string(), detail: z.string() })),
  promoted_chunks: z.number(),
  flagged_chunks: z.number(),
  metadata_fields_applied: z.array(z.string()),
  metadata_fields_held_back: z.array(z.string()),
  attempts: z.number(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type CutoverReport = z.infer<typeof CutoverReportSchema>;

// Mirrors backend app/services/scraping.py's ScrapeReport exactly -- the
// real payload a scrape_university Celery task returns on success. Note:
// no `success` field -- a scrape that partially failed (pages_failed > 0,
// delta_check_error set) still completes normally at the Celery level.
export const ScrapeReportSchema = z.object({
  master_university_id: z.string(),
  pages_scraped: z.number(),
  pages_failed: z.number(),
  failed_urls: z.array(z.string()),
  pdf_sections_chunked: z.number(),
  chunks_superseded: z.number(),
  chunks_created: z.number(),
  chunk_ids: z.array(z.number()),
  pinecone_upserted: z.boolean(),
  delta_fields: z.array(z.string()),
  staged_delta_ids: z.array(z.number()),
  delta_check_error: z.string().nullable(),
});
export type ScrapeReport = z.infer<typeof ScrapeReportSchema>;

// Generic Celery task-status lookup (GET /tasks/{id}) -- `result`/`error`
// shape depends entirely on which task this task_id belongs to; callers
// parse `result` with the specific report schema they're expecting
// (ScrapeReportSchema / CutoverReportSchema) once status === "success".
export const TaskStatusSchema = z.object({
  task_id: z.string(),
  status: z.enum(["pending", "running", "success", "failure"]),
  celery_state: z.string(),
  result: z.unknown().nullable(),
  error: z.string().nullable(),
});
export type TaskStatus = z.infer<typeof TaskStatusSchema>;

// ── alumni pipeline ──

export const AlumniProfileSchema = z.object({
  alumni_previous_major: z.string().nullable(),
  alumni_previous_degree_level: z.string().nullable(),
  alumni_cgpa: z.number().nullable(),
  alumni_grade_descriptor: z.string().nullable(),
  alumni_previous_degree_completion_year: z.number().nullable(),
  alumni_english_test_type: z.enum(["ielts", "pte", "toefl", "other"]).nullable(),
  alumni_english_test_score: z.number().nullable(),
  alumni_moi_accepted: z.boolean().nullable(),
  alumni_english_requirement_waived: z.boolean().nullable(),
  alumni_nationality: z.string().nullable(),
  alumni_current_residence_country: z.string().nullable(),
  alumni_work_experience_years: z.number().nullable(),
  alumni_publications_count: z.number().nullable(),
  alumni_got_scholarship: z.boolean().nullable(),
  alumni_scholarship_amount: z.number().nullable(),
  alumni_original_pref_countries: z.array(z.string()),
  alumni_visa_rejection_history: z.array(z.string()),
  alumni_preferred_subjects: z.array(z.string()),
  alumni_preferred_intakes: z.array(z.string()),
});
export type AlumniProfile = z.infer<typeof AlumniProfileSchema>;

export const BatchDocumentStatusSchema = z.object({
  upload_id: z.string(),
  original_filename: z.string(),
  pii_redactions: z.number(),
  extraction_error: z.string().nullable(),
  extracted_profile: AlumniProfileSchema.partial().passthrough().nullable(),
  filename_key_mismatch: z.boolean(),
  created_at: z.string(),
});
export type BatchDocumentStatus = z.infer<typeof BatchDocumentStatusSchema>;

const DocumentRefSchema = z.object({
  upload_id: z.string(),
  original_filename: z.string(),
});

// One per merged_profile field, always present (not just conflicting ones):
// which document(s) it came from, and whether same-authority-tier sources
// genuinely disagreed (app/services/alumni_merge.py's FieldSource).
export const FieldSourceSchema = z.object({
  sources: z.array(DocumentRefSchema),
  conflicting: z.boolean(),
});
export type FieldSource = z.infer<typeof FieldSourceSchema>;

export const OutcomeRequestSchema = z.object({
  master_university_id: z.string(),
  enrolled_course: z.string(),
  intake: z.string(),
  degree_level: z.string(),
});

export const StagedBatchSchema = z.object({
  batch_id: z.string(),
  documents: z.array(BatchDocumentStatusSchema),
  merged_profile: AlumniProfileSchema.partial().passthrough(),
  field_sources: z.record(z.string(), FieldSourceSchema),
  merge_error: z.string().nullable(),
  confirmed_profile: AlumniProfileSchema.partial().passthrough().nullable(),
  review_status: z.string(),
  alumni_id: z.string().nullable(),
  existing_outcome: OutcomeRequestSchema.nullable(),
  has_late_append: z.boolean(),
  created_at: z.string(),
  // set once, by the first successful outcome confirmation, and never
  // cleared afterwards -- the reliable "was this batch EVER stored" signal.
  // Unlike alumni_id (nulled by a profile hard-delete) or review_status
  // (reset by a later add-documents reopen), this stays truthy regardless.
  stored_at: z.string().nullable(),
});
export type StagedBatch = z.infer<typeof StagedBatchSchema>;

export const BulkUploadResultSchema = z.object({
  batch_id: z.string(),
  documents: z.array(BatchDocumentStatusSchema),
});
export type BulkUploadResult = z.infer<typeof BulkUploadResultSchema>;

export const DiscardedBatchSchema = z.object({
  batch_id: z.string(),
  documents_deleted: z.number(),
});
export type DiscardedBatch = z.infer<typeof DiscardedBatchSchema>;

// GET /alumni/upload-status/{attempt_id} -- the bulk-upload/add-documents
// requests are fully synchronous (no Celery task), so this is NOT a
// task-polling result like ScrapeReport/CutoverReport. It only answers
// "what happened to the request I started before the connection dropped,"
// backed by a short-lived Redis key (app/services/upload_status.py) that
// bulk_upload/add_documents set at the start and clear at the end of their
// own (unchanged) synchronous work.
export const UploadStatusResponseSchema = z.object({
  status: z.enum(["processing", "done", "failed", "unknown"]),
  batch_id: z.string().nullable(),
  error: z.string().nullable(),
});
export type UploadStatusResponse = z.infer<typeof UploadStatusResponseSchema>;

export const DeleteAlumniProfileReportSchema = z.object({
  alumni_id: z.string(),
  batches_unlinked: z.number(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type DeleteAlumniProfileReport = z.infer<typeof DeleteAlumniProfileReportSchema>;

export const StoredAlumniSchema = z.object({
  alumni_id: z.string(),
  batch_id: z.string(),
  master_university_id: z.string(),
  enrolled_course: z.string(),
  intake: z.string(),
  degree_level: z.string(),
  success_story: z.string(),
  embedding_synced: z.boolean(),
});
export type StoredAlumni = z.infer<typeof StoredAlumniSchema>;

export type OutcomePayload = {
  master_university_id: string;
  enrolled_course: string;
  intake: string;
  degree_level: string;
};

export const SectionCandidateSchema = z.object({
  section_index: z.number(),
  heading: z.string().nullable(),
  content: z.string(),
  char_count: z.number(),
  suggested_data_type: z.string().nullable(),
  already_selected: z.boolean(),
});
export type SectionCandidate = z.infer<typeof SectionCandidateSchema>;

// Pre-deploy security fix: universities.py/alumni.py/pdfs.py are now gated by
// the same require_shared_secret dependency student_submissions.py already
// used (docs/roadmap.md) -- that secret must never reach the browser, so this
// no longer hits NEXT_PUBLIC_API_URL directly. src/app/api/backend/[...path]
// is a same-origin, server-side catch-all proxy that attaches the secret and
// forwards to the real backend, the same reasoning requestLocal() below
// already applies to submissions/records/leads.
async function request<T>(
  schema: z.ZodType<T>,
  path: string,
  init?: RequestInit,
): Promise<T> {
  // FormData bodies set their own multipart Content-Type (with boundary)
  const isForm = init?.body instanceof FormData;
  const response = await fetch(`/api/backend${path}`, {
    ...init,
    headers: isForm
      ? init?.headers
      : { "Content-Type": "application/json", ...init?.headers },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const rawDetail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    if (typeof rawDetail === "string") {
      throw new ApiError(rawDetail);
    }
    if (
      rawDetail !== null &&
      typeof rawDetail === "object" &&
      "message" in rawDetail &&
      typeof (rawDetail as { message: unknown }).message === "string"
    ) {
      const rawReasons = (rawDetail as { reasons?: unknown }).reasons;
      const reasons = Array.isArray(rawReasons)
        ? rawReasons.filter((r): r is string => typeof r === "string")
        : undefined;
      const rawTaskId = (rawDetail as { task_id?: unknown }).task_id;
      const rawElapsed = (rawDetail as { elapsed_seconds?: unknown }).elapsed_seconds;
      const lockConflict =
        "task_id" in rawDetail
          ? {
              taskId: typeof rawTaskId === "string" ? rawTaskId : null,
              elapsedSeconds: typeof rawElapsed === "number" ? rawElapsed : null,
            }
          : undefined;
      throw new ApiError((rawDetail as { message: string }).message, reasons, lockConflict);
    }
    throw new ApiError(`${response.status} ${response.statusText}`);
  }
  return schema.parse(body);
}

// student_submissions (2026-07-31): the real backend routes for this data
// (/admin/submissions*) are gated by the same static shared secret that must
// NEVER reach the browser (see app/api/routes/student_submissions.py's own
// docstring). These hit this Next.js app's OWN dedicated server-side proxy
// routes (src/app/api/submissions/...), which attach the secret server-side
// and are the only thing allowed to know it -- same reasoning request()
// above now applies via the generic src/app/api/backend/[...path] proxy,
// just via one-route-per-endpoint instead of a catch-all (predates that
// generic proxy, no need to migrate an already-working, already-tested path).
// requestLocal fetches a same-origin, relative path -- no API_URL prefix.
// Optional `init` (e.g. a PATCH with a JSON body) forwards straight to
// fetch, same as request()'s own init parameter.
async function requestLocal<T>(schema: z.ZodType<T>, path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const rawDetail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    throw new ApiError(typeof rawDetail === "string" ? rawDetail : `${response.status} ${response.statusText}`);
  }
  return schema.parse(body);
}

export const SubmissionDocumentInfoSchema = z.object({
  document_id: z.string(),
  original_filename: z.string(),
  document_type: z.string().nullable(),
  extraction_error: z.string().nullable(),
  uploaded_at: z.string(),
  // migration b3d9f27a5e61 (2026-08-06): null for documents uploaded before it existed.
  file_size_bytes: z.number().nullable(),
});
export type SubmissionDocumentInfo = z.infer<typeof SubmissionDocumentInfoSchema>;

// Passthrough -- this mirrors the full real SubmissionDetail response.
// Fix B (2026-08-01, /records "View profile" panel): the real academic/
// preference fields a student could have answered are now explicitly
// typed here (previously left to passthrough's untyped catch-all) so the
// student-data-only panel can render each one, correctly typed, with its
// own label -- still .passthrough() for anything not listed (e.g.
// ai_reasoning/recommended_university_ids, §9.15-reserved and always
// null/empty today).
export const SubmissionDetailSchema = z
  .object({
    submission_id: z.string(),
    name: z.string(),
    email: z.string(),
    phone: z.string(),
    counsellor_verified: z.boolean(),
    created_at: z.string(),
    documents: z.array(SubmissionDocumentInfoSchema),
    previous_major: z.string().nullable(),
    previous_degree_level: z.string().nullable(),
    cgpa: z.number().nullable(),
    grade_descriptor: z.string().nullable(),
    english_test_type: z.string().nullable(),
    english_test_score: z.number().nullable(),
    work_experience_years: z.number().nullable(),
    nationality: z.string().nullable(),
    current_residence_country: z.string().nullable(),
    budget_annual_gbp: z.number().nullable(),
    desired_degree_level: z.string().nullable(),
    desired_course: z.string().nullable(),
    preferred_countries: z.array(z.string()),
    scholarship_required: z.boolean().nullable(),
    visa_rejection_history: z.array(z.string()),
  })
  .passthrough();
export type SubmissionDetail = z.infer<typeof SubmissionDetailSchema>;

// Admin record-visibility Phase 2 (renamed from "leads" 2026-08-01): one
// row per stored AI recommendation (not per record) -- see the backend's
// RecordListItem docstring for why. path_label/review_status_label/
// confidence_label are the plain-language display_labels.py mapping --
// additive, the raw path/review_status/meets_threshold values are always
// still present too.
export const RecordCandidateSummarySchema = z.object({
  university_name: z.string(),
  meets_threshold: z.boolean(),
  confidence_label: z.string(),
  rank: z.number(),
  justification: z.string(),
  alumni_id: z.string().nullable(),
  // 2026-08-02 real bug fix: which of the 3 matching tiers produced THIS
  // specific candidate -- alumni_id alone can't distinguish a real
  // approved-corpus candidate from a plain fallback one anymore (both null).
  source: z.string(),
  source_label: z.string(),
});
export type RecordCandidateSummary = z.infer<typeof RecordCandidateSummarySchema>;

export const RecordListItemSchema = z.object({
  ai_response_id: z.number(),
  submission_id: z.string(),
  name: z.string(),
  email: z.string(),
  previous_major: z.string().nullable(),
  desired_degree_level: z.string().nullable(),
  desired_course: z.string().nullable(),
  created_at: z.string(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
  path: z.string(),
  path_label: z.string(),
  opening_message: z.string().nullable(),
  closing_advice: z.string().nullable(),
  improvement_advice: z.string().nullable(),
  data_quality_note: z.string().nullable(),
  ranked_candidates: z.array(RecordCandidateSummarySchema),
});
export type RecordListItem = z.infer<typeof RecordListItemSchema>;

// Feature 2 (2026-08-01): one row PER STUDENT (submission_id), unlike
// RecordListItem's one-row-per-AI-response shape -- see the backend's
// LeadListItem docstring. suggested_universities is names only (no
// confidence/justification, per spec); empty means "No suggestion" either
// because no AI response has ever been stored, or one was stored with zero
// ranked_candidates -- the frontend treats both the same way.
export const LeadListItemSchema = z.object({
  submission_id: z.string(),
  name: z.string(),
  email: z.string(),
  phone: z.string(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
  priority: z.string().nullable(),
  priority_label: z.string(),
  created_at: z.string(),
  suggested_universities: z.array(z.string()),
  document_count: z.number(),
});
export type LeadListItem = z.infer<typeof LeadListItemSchema>;

export const ReviewAiResponseResponseSchema = z.object({
  ai_response_id: z.number(),
  submission_id: z.string(),
  review_status: z.string().nullable(),
  review_status_label: z.string(),
});
export type ReviewAiResponseResponse = z.infer<typeof ReviewAiResponseResponseSchema>;

const AnyReport = z.object({}).passthrough();

export const UniversityCreatedSchema = z
  .object({
    master_university_id: z.string(),
    university_name: z.string(),
  })
  .passthrough();
export type UniversityCreated = z.infer<typeof UniversityCreatedSchema>;

// Admin RBAC (2026-08-03) — real per-user accounts/roles/permissions,
// managed via this page itself rather than manual DB edits (requirement
// 2). Same /api/backend catch-all proxy as everything else above; that
// proxy already attaches the session header (see admin-session.ts).
export const AdminUserSchema = z.object({
  user_id: z.string(),
  email: z.string(),
  role_id: z.string(),
  is_active: z.boolean(),
});
export type AdminUser = z.infer<typeof AdminUserSchema>;

export const AdminRoleSchema = z.object({
  role_id: z.string(),
  display_name: z.string(),
  permission_keys: z.array(z.string()),
});
export type AdminRole = z.infer<typeof AdminRoleSchema>;

// RouteGuard (2026-08-04) -- the current user's own role + effective
// permissions, used purely to decide what to render client-side. Real
// enforcement is still require_permission on every actual data route.
export const MeSchema = z.object({
  email: z.string(),
  role_id: z.string(),
  permission_keys: z.array(z.string()),
});
export type Me = z.infer<typeof MeSchema>;

export const api = {
  listUniversities: () =>
    request(z.array(UniversitySummarySchema), "/universities"),
  createUniversity: (universityName: string, masterUniversityId?: string, country?: string) =>
    request(UniversityCreatedSchema, "/universities", {
      method: "POST",
      body: JSON.stringify({
        university_name: universityName,
        // omit -> the backend generates a uni-<hex> id
        master_university_id: masterUniversityId || null,
        country: country || null,
      }),
    }),
  getUniversity: (id: string) =>
    request(UniversityDetailSchema, `/universities/${id}`),
  // Manual admin correction of the 13 requirement/cost/array/link fields (10 of
  // which the scrape/delta pipeline can also confirm; available_intakes/
  // available_degrees/apply_url are manual-only) -- distinct from that path
  // (see backend update_requirements).
  updateRequirements: (
    id: string,
    patch: Record<string, number | boolean | string[] | string | null>,
  ) =>
    request(UniversityMetadataSchema, `/universities/${id}/requirements`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  // Scrape / Re-scrape trigger — with a selection, only those sources run.
  // Returns only the enqueue ack; poll getTaskStatus(task_id) for the real
  // ScrapeReport once the task finishes.
  scrape: (id: string, selection?: ScrapeSelection) =>
    request(ScrapeEnqueueResponseSchema, `/universities/${id}/scrape`, {
      method: "POST",
      ...(selection ? { body: JSON.stringify(selection) } : {}),
    }),
  // Cutover (promotes staged chunks + auto-applies non-conflicting metadata
  // fields). Returns only the enqueue ack; poll getTaskStatus(task_id) for
  // the real CutoverReport once the task finishes.
  cutover: (id: string) =>
    request(CutoverEnqueueResponseSchema, `/universities/${id}/cutover`, { method: "POST" }),
  // Generic Celery task-status lookup, reused by Scrape and Cutover polling.
  getTaskStatus: (taskId: string) => request(TaskStatusSchema, `/tasks/${taskId}`),
  // Resolve one pending field-row -- live immediately, not deferred to a
  // future cutover. `value` is required (and only used) for "edit".
  resolveDeltaField: (
    id: string,
    fieldId: number,
    action: "keep" | "accept" | "edit",
    value?: unknown,
  ) =>
    request(ResolvedFieldSchema, `/universities/${id}/delta/${fieldId}/review`, {
      method: "POST",
      body: JSON.stringify({ action, value: value ?? null }),
    }),
  // Delete Entity — Pinecone-first cascade
  deleteUniversity: (id: string) =>
    request(AnyReport, `/universities/${id}`, { method: "DELETE" }),
  // Clean Up / Purge — hard delete of retired content. Synchronous: this IS
  // the real, final report, not an enqueue ack.
  purge: (id: string) =>
    request(PurgeReportSchema, `/universities/${id}/purge`, { method: "POST" }),

  // Discover / Sync Links (both directions: new candidates + stale whitelisted)
  discoverLinks: (id: string, url: string, search: string | null) =>
    request(DiscoverResponseSchema, `/universities/${id}/discover-links`, {
      method: "POST",
      body: JSON.stringify({ url, search }),
    }),
  addWhitelistUrls: (id: string, urls: string[]) =>
    request(AnyReport, `/universities/${id}/whitelist`, {
      method: "POST",
      body: JSON.stringify({ urls }),
    }),

  // PDF upload (multipart; the review/select-sections flow follows it)
  uploadPdf: (id: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request(AnyReport, `/universities/${id}/pdfs`, {
      method: "POST",
      body: form,
    });
  },

  // PDF section review (mirrors discover-links: candidates, then selection)
  listSections: (id: string, pdfId: string) =>
    request(
      z.object({ sections: z.array(SectionCandidateSchema) }),
      `/universities/${id}/pdfs/${pdfId}/sections`,
    ),
  selectSections: (id: string, pdfId: string, sectionIndexes: number[]) =>
    request(AnyReport, `/universities/${id}/pdfs/${pdfId}/sections`, {
      method: "POST",
      body: JSON.stringify({ section_indexes: sectionIndexes }),
    }),

  // Remove (flag cascade) / Restore (un-flag)
  removeUrl: (id: string, urlId: number) =>
    request(AnyReport, `/universities/${id}/whitelist/${urlId}/remove`, {
      method: "POST",
    }),
  restoreUrl: (id: string, urlId: number) =>
    request(AnyReport, `/universities/${id}/whitelist/${urlId}/restore`, {
      method: "POST",
    }),
  removePdf: (id: string, pdfId: string) =>
    request(AnyReport, `/universities/${id}/pdfs/${pdfId}/remove`, {
      method: "POST",
    }),
  // Manual, admin-triggered flag cascade over source_type='excel' chunks +
  // data_source flip -- separate from cutover entirely (excel_removal.py)
  removeExcelData: (id: string) =>
    request(AnyReport, `/universities/${id}/remove-excel-data`, {
      method: "POST",
    }),
  restorePdf: (id: string, pdfId: string) =>
    request(AnyReport, `/universities/${id}/pdfs/${pdfId}/restore`, {
      method: "POST",
    }),
  removeSection: (id: string, pdfId: string, sectionId: number) =>
    request(
      AnyReport,
      `/universities/${id}/pdfs/${pdfId}/sections/${sectionId}/remove`,
      { method: "POST" },
    ),
  restoreSection: (id: string, pdfId: string, sectionId: number) =>
    request(
      AnyReport,
      `/universities/${id}/pdfs/${pdfId}/sections/${sectionId}/restore`,
      { method: "POST" },
    ),

  // ── alumni pipeline ──
  // attemptId is a caller-generated correlation token (crypto.randomUUID()),
  // never an idempotency key -- a retry with the same or a different
  // attemptId still fully re-runs and can still create a duplicate batch.
  // It only lets checkUploadStatus look up THIS specific attempt if the
  // connection drops before this synchronous call's response arrives --
  // see app/services/upload_status.py. Omit it to skip tracking entirely.
  alumniBulkUpload: (files: File[], attemptId?: string): Promise<BulkUploadResult> => {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    if (attemptId) form.append("attempt_id", attemptId);
    return request(BulkUploadResultSchema, "/alumni/bulk-upload", {
      method: "POST",
      body: form, // browser sets the multipart boundary
    });
  },
  // add_documents already knows batch_id before its slow work starts, so it
  // tracks status under attemptId = batchId itself -- no separate token
  // needed here, just poll checkUploadStatus(batchId) if this is interrupted.
  alumniAddDocuments: (batchId: string, files: File[]): Promise<StagedBatch> => {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    return request(StagedBatchSchema, `/alumni/${batchId}/documents`, {
      method: "POST",
      body: form,
    });
  },
  checkUploadStatus: (attemptId: string) =>
    request(UploadStatusResponseSchema, `/alumni/upload-status/${attemptId}`),
  alumniPending: () => request(z.array(StagedBatchSchema), "/alumni/pending"),
  // Real total alumni_profiles row count -- unlike alumniStored's 20-row
  // "recently stored" browsing window, this is the actual count (e.g. for
  // the sidebar nav badge).
  alumniCount: () => request(z.object({ total: z.number() }), "/alumni/count"),
  alumniStored: (limit?: number) =>
    request(
      z.array(StagedBatchSchema),
      `/alumni/stored${limit !== undefined ? `?limit=${limit}` : ""}`,
    ),
  alumniReview: (batchId: string, profile: AlumniProfile) =>
    request(StagedBatchSchema, `/alumni/${batchId}/review`, {
      method: "POST",
      body: JSON.stringify(profile),
    }),
  // Retry the pass-3 AI merge after it failed (merge_error set) — bulk
  // upload/add-documents already run it automatically
  alumniRemergeBatch: (batchId: string) =>
    request(StagedBatchSchema, `/alumni/${batchId}/remerge`, { method: "POST" }),
  alumniOutcome: (batchId: string, outcome: OutcomePayload) =>
    request(StoredAlumniSchema, `/alumni/${batchId}/outcome`, {
      method: "POST",
      body: JSON.stringify(outcome),
    }),
  // Discard — hard delete of a batch never mapped to an outcome
  alumniDiscardBatch: (batchId: string) =>
    request(DiscardedBatchSchema, `/alumni/batch/${batchId}`, {
      method: "DELETE",
    }),
  // Delete Alumni Profile — immediate hard delete (right-to-erasure),
  // Pinecone-first; referencing batches are unlinked, not cascaded
  alumniDeleteProfile: (alumniId: string) =>
    request(DeleteAlumniProfileReportSchema, `/alumni/${alumniId}`, {
      method: "DELETE",
    }),

  // student_submissions (2026-07-31): via this app's own proxy routes, not
  // the real backend directly -- see requestLocal's comment above.
  // (listSubmissions was removed with the /submissions page, Feature 3
  // 2026-08-01 -- /leads now covers document access via getSubmission
  // below + DocumentsPanel, and the underlying backend endpoints are
  // untouched.)
  getSubmission: (submissionId: string) =>
    requestLocal(SubmissionDetailSchema, `/api/submissions/${submissionId}`),

  // Admin record-visibility Phase 2 (renamed from "leads" 2026-08-01) --
  // same proxy-route reasoning as above.
  listRecords: () => requestLocal(z.array(RecordListItemSchema), "/api/records"),
  reviewAiResponse: (aiResponseId: number, reviewStatus: "approved" | "flagged") =>
    requestLocal(ReviewAiResponseResponseSchema, `/api/ai-responses/${aiResponseId}/review`, {
      method: "PATCH",
      body: JSON.stringify({ review_status: reviewStatus }),
    }),

  // Feature 2 (2026-08-01): lead-management list -- distinct page/data
  // shape from /records, same proxy-route reasoning.
  listLeads: () => requestLocal(z.array(LeadListItemSchema), "/api/leads"),

  // Admin RBAC (2026-08-03) -- /settings/user-management's own CRUD (moved
  // from /settings/users 2026-08-06), gated backend-side on the
  // 'admin:manage_users' permission.
  listAdminUsers: () => request(z.array(AdminUserSchema), "/admin-management/users"),
  createAdminUser: (email: string, password: string, roleId: string) =>
    request(AdminUserSchema, "/admin-management/users", {
      method: "POST",
      body: JSON.stringify({ email, password, role_id: roleId }),
    }),
  updateAdminUser: (userId: string, roleId: string, isActive: boolean) =>
    request(AdminUserSchema, `/admin-management/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify({ role_id: roleId, is_active: isActive }),
    }),
  listAdminRoles: () => request(z.array(AdminRoleSchema), "/admin-management/roles"),
  createAdminRole: (roleId: string, displayName: string) =>
    request(AdminRoleSchema, "/admin-management/roles", {
      method: "POST",
      body: JSON.stringify({ role_id: roleId, display_name: displayName }),
    }),
  setRolePermissions: (roleId: string, permissionKeys: string[]) =>
    request(AdminRoleSchema, `/admin-management/roles/${roleId}/permissions`, {
      method: "PATCH",
      body: JSON.stringify({ permission_keys: permissionKeys }),
    }),
  // 204 No Content on success. Blocked server-side with a 409 (surfaced as
  // an ApiError) while any real admin_users row still has this role --
  // real safety check, not just the frontend's own pre-check below.
  deleteAdminRole: (roleId: string) =>
    request(z.null(), `/admin-management/roles/${roleId}`, { method: "DELETE" }),
  listAllPermissions: () => request(z.array(z.string()), "/admin-management/permissions"),

  // The reset icon next to a user (2026-08-06) -- an authenticated admin
  // acting on someone else. Always reports `sent: true` once a real token
  // exists in Redis and the send was attempted; a delivery failure past
  // that point degrades silently server-side (see email.py), same as the
  // widget's own OTP send.
  triggerPasswordReset: (userId: string) =>
    request(z.object({ sent: z.boolean() }), `/admin-management/users/${userId}/reset-password`, {
      method: "POST",
    }),

  // RouteGuard (2026-08-04)
  me: () => request(MeSchema, "/admin-auth/me"),

  // Public (no session yet) -- whoever clicks the emailed link hits this.
  // A 400 (invalid/expired/already-used token) or 422 (weak new password)
  // surfaces as a real ApiError with the backend's own message.
  resetPassword: (token: string, newPassword: string) =>
    request(z.object({ ok: z.boolean() }), "/admin-auth/reset-password", {
      method: "POST",
      body: JSON.stringify({ token, new_password: newPassword }),
    }),
};
