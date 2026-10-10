import { z } from "zod";
import { request } from "./client";

// 2026-10 Pinecone embedding-quota incident: one-off admin action that
// re-embeds every university chunk / alumni story / approved-corpus text
// via Gemini (backend's own gemini_embed.py) and upserts it back into the
// SAME Pinecone index. Enqueue + poll getTaskStatus (universitiesApi,
// generic GET /tasks/{id}), same pattern as Scrape/Cutover/Purge.
export const EmbeddingMigrationEnqueueResponseSchema = z.object({
  task_id: z.string(),
});

export const EmbeddingMigrationReportSchema = z.object({
  university_chunks_total: z.number(),
  university_chunks_migrated: z.number(),
  alumni_total: z.number(),
  alumni_migrated: z.number(),
  approved_corpus_total: z.number(),
  approved_corpus_migrated: z.number(),
  errors: z.array(z.string()),
});
export type EmbeddingMigrationReport = z.infer<typeof EmbeddingMigrationReportSchema>;

export const embeddingMigrationApi = {
  runEmbeddingMigration: () =>
    request(EmbeddingMigrationEnqueueResponseSchema, "/embedding-migration/run", {
      method: "POST",
    }),
};
