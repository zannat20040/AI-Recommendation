import { CutoverReportSchema, PurgeReportSchema, OldDataReportSchema, ScrapeReportSchema } from "./api";

// success = real work happened, no problems. pending = nothing broke, but
// nothing (or only some) of the intended effect happened either -- attention
// may be useful, it isn't an alarm. error = something actually failed.
export type ResultTier = "success" | "pending" | "error";
export type FormattedResult = { tier: ResultTier; message: string };

// Turns a real ScrapeReport into a message with real counts. ScrapeReport
// has no `success` field at all (see api.ts) -- a scrape that partially
// failed still completes normally at the Celery level, so the tier here is
// derived from the report's own data (pages_failed / delta_check_error),
// never assumed from the fact that we got a result at all.
export function formatScrapeResult(raw: unknown): FormattedResult {
  const parsed = ScrapeReportSchema.safeParse(raw);
  if (!parsed.success) {
    return { tier: "error", message: "Scrape finished, but the result couldn't be read." };
  }
  const r = parsed.data;
  const tier =
    r.pages_failed === 0 && !r.delta_check_error && r.pinecone_upserted ? "success" : "error";

  // A real, honest "nothing changed" beats a bare "0 pages scraped" -- that
  // phrasing reads as failure for a PDF-only university (pages_scraped is
  // always 0 there), even on a genuine success with real PDF content staged
  // or with truly nothing new to stage.
  if (tier === "success" && r.chunks_created === 0) {
    return { tier, message: "Scrape completed — no new content to stage." };
  }

  const parts: string[] = [];
  // Only mention page count when it's real or the university has no PDFs at
  // all -- a PDF-only scrape has pages_scraped=0 by definition, and leading
  // with that number there is misleading, not informative.
  if (r.pages_scraped > 0 || r.pdfs_chunked === 0) {
    parts.push(`${r.pages_scraped} page${r.pages_scraped === 1 ? "" : "s"} scraped`);
  }
  if (r.pdfs_chunked > 0) {
    parts.push(`${r.pdfs_chunked} PDF${r.pdfs_chunked === 1 ? "" : "s"} processed`);
  }
  if (r.chunks_created > 0) {
    parts.push(`${r.chunks_created} chunk${r.chunks_created === 1 ? "" : "s"} staged`);
  }
  if (r.pages_failed > 0) {
    parts.push(`${r.pages_failed} page${r.pages_failed === 1 ? "" : "s"} failed`);
  }
  if (!r.pinecone_upserted) {
    parts.push(
      r.pinecone_error
        ? `vector sync failed, chunks orphaned: ${r.pinecone_error}`
        : "vector sync failed, chunks orphaned",
    );
  }
  if (r.delta_check_error) {
    parts.push(`fact-check failed: ${r.delta_check_error}`);
  }
  return { tier, message: `${parts.join(", ")}.` };
}

// Turns a real CutoverReport into a message with real counts.
//
// This is the exact bug this whole mechanism exists to fix: a cutover that
// found nothing to promote (or any other completeness failure) still
// completes normally at the Celery level -- `status: "success"` at the
// /tasks/{id} layer. `r.success` (the report's OWN field), not the Celery
// state, is what decides whether this renders as success or not. Never let
// Celery's terminal state alone stand in for this.
//
// Within `!r.success`, `completeness_passed` is what separates "broken" from
// "attention-needed-but-not-broken": check_completeness runs BEFORE any
// chunk/vector is touched, so completeness_passed=false (nothing_staged, a
// URL needing a retry, orphaned staging chunks, missing vectors) means
// nothing was harmed -- the flip simply never ran. completeness_passed=true
// here means a flip WAS attempted (Postgres/Pinecone actually touched) and
// failed, or its revert also failed -- that's a real failure, potentially
// leaving the two stores out of sync, and stays red.
export function formatCutoverResult(raw: unknown): FormattedResult {
  const parsed = CutoverReportSchema.safeParse(raw);
  if (!parsed.success) {
    return { tier: "error", message: "Cutover finished, but the result couldn't be read." };
  }
  const r = parsed.data;
  if (!r.success) {
    const reason = r.issues[0]?.detail ?? r.error ?? "unknown reason";
    return {
      tier: r.completeness_passed ? "error" : "pending",
      message: `Nothing was published: ${reason}`,
    };
  }
  const parts = [`${r.promoted_chunks} chunk${r.promoted_chunks === 1 ? "" : "s"} published`];
  if (r.flagged_chunks > 0) {
    parts.push(`${r.flagged_chunks} old chunk${r.flagged_chunks === 1 ? "" : "s"} retired`);
  }
  if (r.metadata_fields_applied.length > 0) {
    parts.push(
      `${r.metadata_fields_applied.length} field${r.metadata_fields_applied.length === 1 ? "" : "s"} updated`,
    );
  }
  if (r.metadata_fields_held_back.length > 0) {
    parts.push(
      `${r.metadata_fields_held_back.length} field${r.metadata_fields_held_back.length === 1 ? "" : "s"} held back (conflicting)`,
    );
  }
  return { tier: "success", message: `${parts.join(", ")}.` };
}

// Purge moved off the blocking request/response cycle onto the same
// enqueue+poll pattern as Scrape/Cutover (2026-10) -- this now parses the
// polled task result the same way formatScrapeResult/formatCutoverResult
// do, rather than taking an already-typed PurgeReport straight off the
// response. Same tier principle as the two above: the tier/message come
// from the report's own counts, not from the task merely completing.
// A zero-effect purge (success=true, nothing retired to remove) stays
// "success" rather than "pending" -- unlike cutover's nothing_staged, there's
// no follow-up action implied here, it's simply confirmation there was
// nothing to clean up.
export function formatOldDataResult(raw: unknown): FormattedResult {
  const parsed = OldDataReportSchema.safeParse(raw);
  if (!parsed.success) {
    return { tier: "error", message: "Delete finished, but the result couldn't be read." };
  }
  const r = parsed.data;
  if (!r.success) {
    return { tier: "error", message: r.error ?? "Deleting old data failed." };
  }
  const cleared = r.requirements_cleared ? " Requirement values cleared." : "";
  return {
    tier: "success",
    message: `Deleted ${r.chunks_deleted} chunks, ${r.pdfs_deleted} PDFs, ${r.urls_deleted} links and ${r.course_entries_deleted} old course entries.${cleared}`,
  };
}

export function formatPurgeResult(raw: unknown): FormattedResult {
  const parsed = PurgeReportSchema.safeParse(raw);
  if (!parsed.success) {
    return { tier: "error", message: "Clean up finished, but the result couldn't be read." };
  }
  const r = parsed.data;
  if (!r.success) {
    return { tier: "error", message: r.error ?? "Clean up failed." };
  }
  const total = r.chunks_deleted + r.urls_deleted + r.pdfs_deleted;
  if (total === 0) {
    return { tier: "success", message: "Nothing to clean up — no retired content was found." };
  }
  const parts: string[] = [];
  if (r.chunks_deleted > 0) parts.push(`${r.chunks_deleted} chunk${r.chunks_deleted === 1 ? "" : "s"}`);
  if (r.urls_deleted > 0) parts.push(`${r.urls_deleted} removed link${r.urls_deleted === 1 ? "" : "s"}`);
  if (r.pdfs_deleted > 0) parts.push(`${r.pdfs_deleted} PDF${r.pdfs_deleted === 1 ? "" : "s"}`);
  return { tier: "success", message: `Cleaned up ${parts.join(", ")}.` };
}
