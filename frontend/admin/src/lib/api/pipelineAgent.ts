import { z } from "zod";
import { request } from "./client";

export const PipelineAgentEnqueueResponseSchema = z.object({
  run_id: z.string(),
  task_id: z.string(),
});
export type PipelineAgentEnqueueResponse = z.infer<typeof PipelineAgentEnqueueResponseSchema>;

export const PipelineAgentRunSummarySchema = z.object({
  run_id: z.string(),
  celery_task_id: z.string(),
  requested_by: z.string(),
  target_university_ids: z.array(z.string()),
  status: z.enum(["running", "done", "failed"]),
  error: z.string().nullable(),
  started_at: z.string(),
  finished_at: z.string().nullable(),
});
export type PipelineAgentRunSummary = z.infer<typeof PipelineAgentRunSummarySchema>;

export const PipelineAgentUniversityRunSchema = z.object({
  master_university_id: z.string(),
  status: z.enum(["running", "done", "failed", "skipped_locked"]),
  summary: z.record(z.string(), z.unknown()).nullable(),
  error: z.string().nullable(),
  started_at: z.string(),
  finished_at: z.string().nullable(),
});
export type PipelineAgentUniversityRun = z.infer<typeof PipelineAgentUniversityRunSchema>;

export const PipelineAgentStageLogEntrySchema = z.object({
  id: z.number(),
  master_university_id: z.string().nullable(),
  stage: z.string(),
  outcome: z.enum(["ok", "skipped", "error"]),
  detail: z.record(z.string(), z.unknown()),
  created_at: z.string(),
});
export type PipelineAgentStageLogEntry = z.infer<typeof PipelineAgentStageLogEntrySchema>;

export const PipelineAgentFieldResearchLogEntrySchema = z.object({
  id: z.number(),
  master_university_id: z.string(),
  course_entry_id: z.number().nullable(),
  field_path: z.string(),
  outcome: z.string(),
  value_json: z.unknown().nullable(),
  source_url: z.string().nullable(),
  evidence: z.string().nullable(),
  confidence: z.number().nullable(),
  created_at: z.string(),
});
export type PipelineAgentFieldResearchLogEntry = z.infer<
  typeof PipelineAgentFieldResearchLogEntrySchema
>;

export const PipelineAgentRunDetailSchema = PipelineAgentRunSummarySchema.extend({
  universities: z.array(PipelineAgentUniversityRunSchema),
  stage_log: z.array(PipelineAgentStageLogEntrySchema),
  field_research_log: z.array(PipelineAgentFieldResearchLogEntrySchema),
});
export type PipelineAgentRunDetail = z.infer<typeof PipelineAgentRunDetailSchema>;

export const pipelineAgentApi = {
  // Fully autonomous, zero-human-checkpoint run of the whole CRM-sync ->
  // mapping -> missing-field research -> scrape -> cutover -> cleanup
  // pipeline for the given universities. Returns only the enqueue ack --
  // watch its progress via getPipelineAgentRun(run_id).
  runPipelineAgent: (universityIds: string[]) =>
    request(PipelineAgentEnqueueResponseSchema, "/pipeline-agent/run", {
      method: "POST",
      body: JSON.stringify({ university_ids: universityIds }),
    }),
  listPipelineAgentRuns: () =>
    request(z.array(PipelineAgentRunSummarySchema), "/pipeline-agent/runs"),
  getPipelineAgentRun: (runId: string) =>
    request(PipelineAgentRunDetailSchema, `/pipeline-agent/runs/${runId}`),
};
