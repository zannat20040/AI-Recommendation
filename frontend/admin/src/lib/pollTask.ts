import { api } from "./api";

// Fixed poll cadence -- only maxAttempts varies per call site (Scrape and
// Cutover have very different realistic durations; see each page's usage).
export const POLL_INTERVAL_MS = 2000;

// A full-site scrape realistically runs much longer than a cutover flip, so
// each gets its own attempt ceiling rather than one shared constant. Past
// the ceiling, polling stops and the caller shows a "still running" state --
// it does not claim failure, and does not poll forever. Exported here (not
// redefined per page) so both admin pages that poll Scrape/Cutover
// (page.tsx, universities/[id]/page.tsx) can't drift out of sync.
export const CUTOVER_MAX_POLL_ATTEMPTS = 60; // 60 * 2s = 2 min
// 600 * 2s = 20 min. Bumped from 5 min (2026-08-05): the real fix for a
// 71-chunk university hitting Gemini 429s (chunk_tagging now goes through a
// real 12/min shared rate limiter, see app/services/llm.py) means a large
// university's chunk-tagging pass is now DELIBERATELY paced rather than
// firing as fast as possible -- ~71 chunks/12-per-min alone is already
// ~6 real minutes, before Firecrawl page-fetch time or a larger site's
// chunk count. The old 5-minute ceiling would time out (show "still
// running") on a perfectly healthy scrape now that it's correctly paced.
export const SCRAPE_MAX_POLL_ATTEMPTS = 600;

// 150 * 2s = 5 min. Purge (2026-10, moved off the blocking request/response
// cycle onto this same enqueue+poll pattern) does a batched Pinecone
// delete-then-confirm (1000 vectors/batch, confirm backoff up to ~15s/batch)
// -- much lighter than a full chunk-tagging scrape, but a university with a
// large flagged/superseded backlog can still take real minutes, not seconds.
export const PURGE_MAX_POLL_ATTEMPTS = 150;

// Real UX fix (2026-08-05): a lock-conflict 409 now carries how long the
// in-flight run has actually been going (ApiError.elapsedSeconds) -- this
// turns that into "started 3m ago" rather than a bare "already running"
// with zero indication of whether it's 10 seconds or 25 minutes along.
export function formatElapsed(seconds: number): string {
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  return `${minutes}m ago`;
}

export type PollOutcome =
  | { kind: "success"; result: unknown }
  | { kind: "failure"; error: string }
  | { kind: "timeout" }
  | { kind: "aborted" };

// Polls GET /tasks/{taskId} at a fixed interval until the task reaches a
// terminal Celery state (success/failure) or maxAttempts is exhausted.
// maxAttempts is a required parameter, not a hardcoded global -- callers
// size it to how long their specific task realistically takes (a cutover
// flip and a full-site scrape are not the same order of magnitude).
//
// On timeout: stops polling and reports "timeout" rather than continuing
// forever or claiming failure -- the task may still finish later, this
// endpoint just isn't going to keep watching it.
//
// `signal`, if given, lets a caller abandon the poll (e.g. the component
// unmounted) without triggering a state update on a dead component --
// checked before every request and every wait.
// `onTick`, if given, fires on every poll with the raw status -- lets a
// caller surface a task's own `progress` meta (e.g. run_embedding_migration_
// task's self.update_state(state="PROGRESS", ...)) live, without changing
// this function's terminal-outcome contract. Optional and purely additive:
// every existing caller that doesn't pass it is unaffected.
export async function pollTaskUntilTerminal(
  taskId: string,
  maxAttempts: number,
  signal?: AbortSignal,
  onTick?: (status: Awaited<ReturnType<typeof api.getTaskStatus>>) => void,
): Promise<PollOutcome> {
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    if (signal?.aborted) return { kind: "aborted" };
    const status = await api.getTaskStatus(taskId);
    onTick?.(status);
    if (status.status === "success") return { kind: "success", result: status.result };
    if (status.status === "failure") {
      return { kind: "failure", error: status.error ?? "task failed" };
    }
    if (signal?.aborted) return { kind: "aborted" };
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
  }
  return { kind: "timeout" };
}
