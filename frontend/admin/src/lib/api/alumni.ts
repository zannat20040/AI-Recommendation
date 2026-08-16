import { z } from "zod";
import { request } from "./client";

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
  // The stored profile's own Pinecone sync state (synced | orphaned), read
  // via alumni_id -- null when alumni_id is null (never stored, or since
  // hard-deleted). Retry Sync eligible only when 'orphaned' AND
  // delete_initiated_at below is also null.
  pinecone_status: z.string().nullable(),
  // non-null = this profile is mid-deletion -- a retry-sync action must
  // exclude it even though pinecone_status also reads 'orphaned' then.
  delete_initiated_at: z.string().nullable(),
});
export type StagedBatch = z.infer<typeof StagedBatchSchema>;

export const BulkUploadResultSchema = z.object({
  batch_id: z.string(),
  documents: z.array(BatchDocumentStatusSchema),
});
export type BulkUploadResult = z.infer<typeof BulkUploadResultSchema>;

// One zip entry that couldn't be read at all (encrypted, corrupted,
// unsupported compression method) -- never became a document row, since
// there was no real byte content to stage. Distinct from an unsupported
// file TYPE (.jpg/.png/etc.), which IS a real row already visible in
// `documents` with its own extraction_error.
export const SkippedZipEntrySchema = z.object({
  filename: z.string(),
  reason: z.string(),
});
export type SkippedZipEntry = z.infer<typeof SkippedZipEntrySchema>;

export const BulkUploadZipResultSchema = z.object({
  batch_id: z.string(),
  documents: z.array(BatchDocumentStatusSchema),
  skipped_entries: z.array(SkippedZipEntrySchema),
});
export type BulkUploadZipResult = z.infer<typeof BulkUploadZipResultSchema>;

export const DiscardedBatchSchema = z.object({
  batch_id: z.string(),
  documents_deleted: z.number(),
});
export type DiscardedBatch = z.infer<typeof DiscardedBatchSchema>;

export const PurgedBatchSchema = z.object({
  batch_id: z.string(),
  documents_deleted: z.number(),
});
export type PurgedBatch = z.infer<typeof PurgedBatchSchema>;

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

// Mirrors backend app/services/retry_sync.py's AlumniRetrySyncReport exactly.
export const AlumniRetrySyncReportSchema = z.object({
  alumni_id: z.string(),
  success: z.boolean(),
  error: z.string().nullable(),
});
export type AlumniRetrySyncReport = z.infer<typeof AlumniRetrySyncReportSchema>;

export type OutcomePayload = {
  master_university_id: string;
  enrolled_course: string;
  intake: string;
  degree_level: string;
};

export const alumniApi = {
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
  // One ZIP = one student's full document folder = one new batch -- same
  // real pipeline as alumniBulkUpload above, just unzipped server-side
  // first. Uploading N zips means N separate calls to this (mirrored by
  // the caller's own Promise.allSettled), never N zips in one request.
  // skipped_entries: zip entries that couldn't be read at all (encrypted,
  // corrupted, unsupported compression) -- distinct from an unsupported
  // file type, which is already a normal row in `documents`.
  alumniBulkUploadZip: (file: File, attemptId?: string): Promise<BulkUploadZipResult> => {
    const form = new FormData();
    form.append("file", file);
    if (attemptId) form.append("attempt_id", attemptId);
    return request(BulkUploadZipResultSchema, "/alumni/bulk-upload-zip", {
      method: "POST",
      body: form,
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
  // Purge — permanent hard delete for a batch stuck in the terminal state
  // (stored, profile since deleted) discard can never reach; rejected (409)
  // if a profile is still linked.
  alumniPurgeBatch: (batchId: string) =>
    request(PurgedBatchSchema, `/alumni/batch/${batchId}/purge`, {
      method: "DELETE",
    }),
  // Delete Alumni Profile — immediate hard delete (right-to-erasure),
  // Pinecone-first; referencing batches are unlinked, not cascaded
  alumniDeleteProfile: (alumniId: string) =>
    request(DeleteAlumniProfileReportSchema, `/alumni/${alumniId}`, {
      method: "DELETE",
    }),
  // Retry Pinecone Sync — re-embeds + re-upserts one orphaned profile's
  // already-stored story; rejected (409) if not eligible, including a
  // profile currently mid-deletion (delete_initiated_at set).
  alumniRetrySync: (alumniId: string) =>
    request(AlumniRetrySyncReportSchema, `/alumni/${alumniId}/retry-sync`, {
      method: "POST",
    }),
};
