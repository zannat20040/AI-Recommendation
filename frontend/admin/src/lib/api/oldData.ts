import { z } from "zod";
import { request } from "./client";

// Mirrors backend app/services/old_data.py.
export const OldDataPreviewSchema = z.object({
  links: z.number(),
  pdfs: z.number(),
  live_chunks: z.number(),
  other_chunks: z.number(),
  course_entries: z.number(),
  requirement_values: z.number(),
  new_live_chunks: z.number(),
  new_staged_chunks: z.number(),
});
export type OldDataPreview = z.infer<typeof OldDataPreviewSchema>;

export const OldDataReportSchema = z.object({
  vectors_deleted: z.number(),
  chunks_deleted: z.number(),
  pdfs_deleted: z.number(),
  urls_deleted: z.number(),
  course_entries_deleted: z.number(),
  requirements_cleared: z.boolean(),
  success: z.boolean(),
  error: z.string().nullable(),
});

const EnqueueSchema = z.object({ task_id: z.string(), master_university_id: z.string() });

export const oldDataApi = {
  previewOldData: (id: string) => request(OldDataPreviewSchema, `/universities/${id}/old-data`),
  deleteOldData: (id: string, confirmName: string, includeRequirements: boolean) =>
    request(EnqueueSchema, `/universities/${id}/old-data/delete`, {
      method: "POST",
      body: JSON.stringify({
        confirm_name: confirmName,
        include_requirements: includeRequirements,
      }),
    }),
};
