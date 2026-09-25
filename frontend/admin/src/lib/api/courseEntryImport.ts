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

export const courseEntryImportApi = {
  // Pulls every international-student course from the real, live CRM
  // (app.shabujglobal.com -- backend/app/services/crm_client.py, strictly
  // read-only) and starts a new import session from it.
  createSessionFromCrm: () =>
    request(ImportSessionSchema, `/course-entries/import/sessions/from-crm`, {
      method: "POST",
    }),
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
