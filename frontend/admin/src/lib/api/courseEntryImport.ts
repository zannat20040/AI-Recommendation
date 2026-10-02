import { z } from "zod";
import { downloadFile, request } from "./client";

export const ImportGroupSchema = z.object({
  key: z.string(),
  university: z.string(),
  campus: z.string(),
  country: z.string(),
  course_count: z.number().int(),
});
export type ImportGroup = z.infer<typeof ImportGroupSchema>;

export const ImportSessionSchema = z.object({
  session_id: z.string(),
  filename: z.string(),
  total_rows: z.number().int(),
  groups: z.array(ImportGroupSchema),
});
export type ImportSession = z.infer<typeof ImportSessionSchema>;

export const MappingEntrySchema = z.object({
  master_university_id: z.string().nullable(),
  university_name: z.string().nullable(),
  skipped: z.boolean(),
});
export type MappingEntry = z.infer<typeof MappingEntrySchema>;

export const ImportMappingSchema = z.record(z.string(), MappingEntrySchema);
export type ImportMapping = z.infer<typeof ImportMappingSchema>;

export const RowOutcomeSchema = z.object({
  row_index: z.number().int(),
  course_name: z.string(),
  university: z.string(),
  outcome: z.string(),
  flags: z.array(z.string()),
  error: z.string().nullable(),
  entry_id: z.number().int().nullable(),
});
export type RowOutcome = z.infer<typeof RowOutcomeSchema>;

export const ValidationReportSchema = z.object({
  total_rows: z.number().int(),
  counts: z.record(z.string(), z.number().int()),
  samples: z.record(z.string(), z.array(RowOutcomeSchema)),
});
export type ValidationReport = z.infer<typeof ValidationReportSchema>;

export const CommitStatusSchema = z.object({
  status: z.enum(["not_started", "processing", "done", "failed"]),
  processed: z.number().int(),
  total: z.number().int(),
  counts: z.record(z.string(), z.number().int()),
  error: z.string().nullable(),
});
export type CommitStatus = z.infer<typeof CommitStatusSchema>;

// Real CRM pull, run as a server-side background task (2026-09-27 fix --
// see course_entry_import.py's own comment: a real ~44.5k-row pull is
// dozens of paginated CRM calls, too slow to hold one browser fetch()
// open for). Survives the tab closing; poll getSyncStatus(sync_id) for
// live progress, same shape as CommitStatus above.
export const SyncStatusSchema = z.object({
  sync_id: z.string(),
  status: z.enum(["not_started", "processing", "done", "failed"]),
  fetched_rows: z.number().int(),
  total_rows: z.number().int().nullable(),
  session_id: z.string().nullable(),
  error: z.string().nullable(),
});
export type SyncStatus = z.infer<typeof SyncStatusSchema>;

// Real CRM intakes (2026-10) -- id is what a sync request actually filters
// by (GET /course-detail?intakeId=...), name/is_open are for the picker.
// is_open mirrors the CRM's own "status" flag (real data: every 2025
// intake is closed, current/upcoming ones are open) -- shown, not hidden,
// since an admin may deliberately want a closed/past intake.
export const IntakeOptionSchema = z.object({
  id: z.number().int(),
  name: z.string(),
  is_open: z.boolean(),
});
export type IntakeOption = z.infer<typeof IntakeOptionSchema>;

export const courseEntryImportApi = {
  // Starts a real CRM pull in the background and returns immediately with
  // a sync_id -- poll getSyncStatus(sync_id) until status is "done", then
  // getSession(status.session_id) for the resulting ImportSession.
  // intakeIds, if given, scopes the pull to just those real CRM intakes
  // (see listCrmIntakes) instead of pulling every course ever entered,
  // including old/closed intakes.
  startSyncFromCrm: (intakeIds?: number[]) =>
    request(SyncStatusSchema, `/course-entries/import/sync`, {
      method: "POST",
      body: intakeIds && intakeIds.length > 0 ? JSON.stringify({ intake_ids: intakeIds }) : undefined,
    }),
  listCrmIntakes: () =>
    request(z.array(IntakeOptionSchema), `/course-entries/import/intakes`),
  getSyncStatus: (syncId: string) =>
    request(SyncStatusSchema, `/course-entries/import/sync/${syncId}/status`),
  getSession: (sessionId: string) =>
    request(ImportSessionSchema, `/course-entries/import/sessions/${sessionId}`),
  // Global, not session-scoped -- every mapping decision ever made,
  // persisted in Postgres, across every CSV/CRM import session (see
  // course_entry_import.py's module docstring for why).
  getMapping: () => request(ImportMappingSchema, `/course-entries/import/mapping`),
  updateMapping: (updates: ImportMapping) =>
    request(ImportMappingSchema, `/course-entries/import/mapping`, {
      method: "PUT",
      body: JSON.stringify(updates),
    }),
  validateSession: (sessionId: string) =>
    request(ValidationReportSchema, `/course-entries/import/sessions/${sessionId}/validate`, {
      method: "POST",
    }),
  commitSession: (sessionId: string) =>
    request(CommitStatusSchema, `/course-entries/import/sessions/${sessionId}/commit`, {
      method: "POST",
    }),
  getCommitStatus: (sessionId: string) =>
    request(CommitStatusSchema, `/course-entries/import/sessions/${sessionId}/commit-status`),
  // Every row's outcome, uncapped -- the review screen only samples a few
  // per outcome, too few to audit hundreds of flagged rows by hand.
  downloadValidationCsv: (sessionId: string) =>
    downloadFile(
      `/course-entries/import/sessions/${sessionId}/validate/export`,
      `${sessionId}-validation.csv`,
    ),
};
