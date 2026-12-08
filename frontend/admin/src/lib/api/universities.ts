import { z } from "zod";
import { request } from "./client";

export const ChunkCountsSchema = z.object({
  staging: z.number(),
  scraped: z.number(),
  flagged: z.number(),
  superseded: z.number(),
  orphaned: z.number(),
  purge_failed: z.number(), // stamped purge_failed_at — purge retry pending
  // status='scraped' AND pinecone_status='orphaned' specifically -- the
  // Retry Sync action's exact eligibility scope, narrower than `orphaned`
  // above (a staging/flagged orphaned chunk already has a working remedy).
  retryable_orphaned: z.number(),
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
  intake_count: z.number(),
  course_count: z.number(),
  pages_needing_paste: z.number(),
  courses_pending_scrape: z.number(),
});
export type UniversitySummary = z.infer<typeof UniversitySummarySchema>;

// One server-side page of the universities list (GET /universities/page):
// search, country, the sync-retry pill and the sort/filter dropdown are applied
// by the backend, which returns only the requested page's rows.
export const UniversityListPageSchema = z.object({
  items: z.array(UniversitySummarySchema),
  page: z.number(),
  page_size: z.number(),
  total: z.number(),
  total_pages: z.number(),
  total_universities: z.number(),
  needs_sync_retry_count: z.number(),
  countries: z.array(z.string()),
});
export type UniversityListPage = z.infer<typeof UniversityListPageSchema>;

export type UniversitySort =
  | "name"
  | "country"
  | "live"
  | "flagged"
  | "no_content"
  | "staged"
  | "needs_paste"
  | "missing_vectors";

export type UniversityListQuery = {
  page: number;
  pageSize: number;
  search: string;
  country: string;
  onlyNeedsSyncRetry: boolean;
  sort: UniversitySort;
};

export const WhitelistUrlRowSchema = z.object({
  id: z.number(),
  url: z.string(),
  status: z.string(),
  last_scrape_error: z.string().nullable(),
  added_at: z.string(),
});
export type WhitelistUrlRow = z.infer<typeof WhitelistUrlRowSchema>;

export const PdfContentSchema = z.object({
  pdf_id: z.string(),
  original_filename: z.string(),
  status: z.string(),
  char_count: z.number(),
  extracted_text: z.string(),
});

export const PdfRowSchema = z.object({
  pdf_id: z.string(),
  original_filename: z.string(),
  status: z.string(),
  uploaded_at: z.string(),
  already_scraped: z.boolean(),
  // Chunks from THIS pdf currently sitting in the staging batch with no
  // Pinecone vector -- lets staff find which PDF is blocking Publish's
  // "N staging chunks orphaned" check without guessing.
  orphaned_staging_count: z.number(),
});
export type PdfRow = z.infer<typeof PdfRowSchema>;

// One status='scraped'/pinecone_status='orphaned' chunk -- Retry Sync's
// exact eligibility scope. preview is a short excerpt, not the full text.
export const RetryableChunkRowSchema = z.object({
  chunk_id: z.number(),
  data_type: z.string().nullable(),
  preview: z.string(),
});
export type RetryableChunkRow = z.infer<typeof RetryableChunkRowSchema>;

// Mirrors backend app/services/retry_sync.py's ChunkRetrySyncReport exactly.
export const ChunkRetrySyncReportSchema = z.object({
  chunk_id: z.number(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type ChunkRetrySyncReport = z.infer<typeof ChunkRetrySyncReportSchema>;

// One completed stage of a scrape run -- mirrors app/services/scrape_progress.py's StageEvent.
export const StageEventSchema = z.object({
  stage: z.string(),
  label: z.string(),
  started_at: z.string(),
  finished_at: z.string(),
  duration_seconds: z.number(),
  detail: z.record(z.string(), z.unknown()),
});
export type StageEvent = z.infer<typeof StageEventSchema>;

// One stage currently in flight -- mirrors scrape_progress.py's CurrentStage.
// A list, not a single field: chunk_and_tag and delta_check now run
// concurrently, so more than one stage can genuinely be running at once.
export const CurrentStageSchema = z.object({
  stage: z.string(),
  label: z.string(),
  started_at: z.string(),
});
export type CurrentStage = z.infer<typeof CurrentStageSchema>;

// One scrape_university run -- mirrors app/services/scrape_progress.py's ScrapeRun.
// current_stages is non-empty only while status='running'; stages carries
// every already-finished stage's own timing, oldest first.
export const ScrapeRunSchema = z.object({
  id: z.number(),
  task_id: z.string(),
  master_university_id: z.string(),
  scrape_type: z.string(),
  status: z.string(),
  started_at: z.string(),
  finished_at: z.string().nullable(),
  current_stages: z.array(CurrentStageSchema),
  stages: z.array(StageEventSchema),
  error: z.string().nullable(),
  result: z.record(z.string(), z.unknown()).nullable(),
});
export type ScrapeRun = z.infer<typeof ScrapeRunSchema>;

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
  retryable_chunks: z.array(RetryableChunkRowSchema),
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
  pdf_ids?: string[];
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

export const PurgeEnqueueResponseSchema = z.object({
  task_id: z.string(),
  master_university_id: z.string(),
});
export type PurgeEnqueueResponse = z.infer<typeof PurgeEnqueueResponseSchema>;

// Mirrors backend app/services/admin_actions.py's PurgeReport exactly -- the
// real payload a purge_university Celery task returns on success (2026-10:
// moved off the blocking request/response cycle onto the same enqueue+poll
// pattern as Scrape/Cutover; this is now the polled task RESULT, not the
// direct HTTP response -- see PurgeEnqueueResponseSchema above for that).
export const PurgeReportSchema = z.object({
  master_university_id: z.string(),
  vectors_deleted: z.number(),
  chunks_deleted: z.number(),
  urls_deleted: z.number(),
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
  pdfs_chunked: z.number(),
  chunks_superseded: z.number(),
  chunks_created: z.number(),
  chunk_ids: z.array(z.number()),
  pinecone_upserted: z.boolean(),
  pinecone_error: z.string().nullable().optional(),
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
  // Only set while a task that reports its own progress (self.update_state
  // (state="PROGRESS", meta={...}), e.g. runEmbeddingMigration) is mid-run --
  // shape is whatever that specific task's own meta dict has.
  progress: z.record(z.string(), z.unknown()).nullable().optional(),
});
export type TaskStatus = z.infer<typeof TaskStatusSchema>;

export const UniversityCreatedSchema = z
  .object({
    master_university_id: z.string(),
    university_name: z.string(),
  })
  .passthrough();
export type UniversityCreated = z.infer<typeof UniversityCreatedSchema>;

const AnyReport = z.object({}).passthrough();

export const universitiesApi = {
  listUniversities: () =>
    request(z.array(UniversitySummarySchema), "/universities"),
  // Server-side paged/filtered list -- what the Universities page uses.
  listUniversitiesPage: (q: UniversityListQuery) => {
    const params = new URLSearchParams({
      page: String(q.page),
      page_size: String(q.pageSize),
      sort: q.sort,
    });
    if (q.search) params.set("search", q.search);
    if (q.country) params.set("country", q.country);
    if (q.onlyNeedsSyncRetry) params.set("only_needs_sync_retry", "true");
    return request(UniversityListPageSchema, `/universities/page?${params.toString()}`);
  },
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

  // Name-only edit (2026-09-26) -- deliberately no merge/combine of two
  // university rows (out of scope). Exists so the data team can clean up
  // an old CRM-CSV-era campus-suffixed name before mapping a real CRM
  // university onto it.
  renameUniversity: (id: string, universityName: string) =>
    request(UniversityMetadataSchema, `/universities/${id}/name`, {
      method: "PATCH",
      body: JSON.stringify({ university_name: universityName }),
    }),

  // Scrape / Re-scrape trigger — with a selection, only those sources run.
  // Returns only the enqueue ack; poll getTaskStatus(task_id) for the real
  // ScrapeReport once the task finishes.
  scrape: (id: string, selection?: ScrapeSelection) =>
    request(ScrapeEnqueueResponseSchema, `/universities/${id}/scrape`, {
      method: "POST",
      ...(selection ? { body: JSON.stringify(selection) } : {}),
    }),
  // Recent scrape runs (live + historical) -- backs the scrape-activity
  // tracking page's "which stage is it on / where did the time go" view.
  getScrapeRuns: (id: string, limit = 20) =>
    request(z.array(ScrapeRunSchema), `/universities/${id}/scrape-runs?limit=${limit}`),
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
  // Clean Up / Purge — hard delete of retired content. Returns only the
  // enqueue ack (2026-10); poll getTaskStatus(task_id) for the real
  // PurgeReport, same pattern as Scrape/Cutover.
  purge: (id: string) =>
    request(PurgeEnqueueResponseSchema, `/universities/${id}/purge`, { method: "POST" }),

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

  // PDF upload (multipart; extracted text is stored, chunking is deferred
  // to an explicit Scrape, mirroring the whitelist URL flow exactly)
  uploadPdf: (id: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request(AnyReport, `/universities/${id}/pdfs`, {
      method: "POST",
      body: form,
    });
  },

  // Remove (flag cascade) / Restore (un-flag)
  removeUrl: (id: string, urlId: number) =>
    request(AnyReport, `/universities/${id}/whitelist/${urlId}/remove`, {
      method: "POST",
    }),
  restoreUrl: (id: string, urlId: number) =>
    request(AnyReport, `/universities/${id}/whitelist/${urlId}/restore`, {
      method: "POST",
    }),
  pdfContent: (id: string, pdfId: string) =>
    request(PdfContentSchema, `/universities/${id}/pdfs/${pdfId}/content`),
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
  // Retry Pinecone Sync — re-embeds + re-upserts one live, orphaned chunk's
  // already-stored text; rejected (409) for anything not status='scraped'/
  // pinecone_status='orphaned'.
  retryChunkSync: (id: string, chunkId: number) =>
    request(ChunkRetrySyncReportSchema, `/universities/${id}/chunks/${chunkId}/retry-sync`, {
      method: "POST",
    }),
};
