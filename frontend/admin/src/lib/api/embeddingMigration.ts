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
  university_chunks_skipped: z.number(),
  alumni_total: z.number(),
  alumni_migrated: z.number(),
  alumni_skipped: z.number(),
  approved_corpus_total: z.number(),
  approved_corpus_migrated: z.number(),
  approved_corpus_skipped: z.number(),
  errors: z.array(z.string()),
});
export type EmbeddingMigrationReport = z.infer<typeof EmbeddingMigrationReportSchema>;

// Redis-backed (not localStorage), so this resumes correctly even after a
// page refresh, a closed tab, or from a different browser/device entirely
// -- the Maintenance page calls this on mount to decide whether to show
// "idle" or resume polling an already-in-flight run.
export const EmbeddingMigrationCurrentResponseSchema = z.object({
  task_id: z.string().nullable(),
});

// Real incident (2026-10): a wedged run occupied the single (--pool=solo)
// worker for 2+ hours, silently blocking every run enqueued after it, with
// no SSH/Dokploy access to recover. Clears the running-lock immediately
// and asks Celery to revoke/terminate the task as a best effort.
export const EmbeddingMigrationCancelResponseSchema = z.object({
  cancelled_task_id: z.string().nullable(),
});

// Real, live RAM/disk headroom on the exact container the Celery worker
// runs in -- lets an admin without SSH or a Dokploy dashboard still
// answer "would self-hosting an embedding model fit on this server?"
// from inside the admin panel itself.
export const ServerResourcesSchema = z.object({
  memory_total_gb: z.number().nullable(),
  memory_available_gb: z.number().nullable(),
  disk_total_gb: z.number(),
  disk_free_gb: z.number(),
});
export type ServerResources = z.infer<typeof ServerResourcesSchema>;

export const embeddingMigrationApi = {
  getServerResources: () =>
    request(ServerResourcesSchema, "/embedding-migration/server-resources"),
  // force=false (default): skips any row already confirmed migrated to
  // Gemini, so re-running doesn't re-burn Gemini calls on rows an earlier
  // run already finished. force=true reprocesses everything eligible.
  runEmbeddingMigration: (force = false) =>
    request(
      EmbeddingMigrationEnqueueResponseSchema,
      `/embedding-migration/run${force ? "?force=true" : ""}`,
      { method: "POST" },
    ),
  getCurrentEmbeddingMigration: () =>
    request(EmbeddingMigrationCurrentResponseSchema, "/embedding-migration/current"),
  cancelEmbeddingMigration: () =>
    request(EmbeddingMigrationCancelResponseSchema, "/embedding-migration/cancel", {
      method: "POST",
    }),
};
