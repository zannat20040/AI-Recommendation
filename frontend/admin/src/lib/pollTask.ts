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
export const SCRAPE_MAX_POLL_ATTEMPTS = 150; // 150 * 2s = 5 min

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
export async function pollTaskUntilTerminal(
  taskId: string,
  maxAttempts: number,
  signal?: AbortSignal,
): Promise<PollOutcome> {
  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    if (signal?.aborted) return { kind: "aborted" };
    const status = await api.getTaskStatus(taskId);
    if (status.status === "success") return { kind: "success", result: status.result };
    if (status.status === "failure") {
      return { kind: "failure", error: status.error ?? "task failed" };
    }
    if (signal?.aborted) return { kind: "aborted" };
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
  }
  return { kind: "timeout" };
}
