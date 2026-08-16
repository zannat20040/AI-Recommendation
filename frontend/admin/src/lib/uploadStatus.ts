import { api } from "./api";

// Same fixed-interval, bounded-attempts, never-poll-forever philosophy as
// pollTask.ts -- but this is NOT waiting for a Celery task to reach a
// terminal state. bulk_upload/add_documents are synchronous; this only
// answers "what happened to the request I started before the connection
// dropped, now that the page has reloaded" from the short-lived Redis key
// those endpoints set (app/services/upload_status.py).
export const UPLOAD_STATUS_POLL_INTERVAL_MS = 3000;
export const UPLOAD_STATUS_MAX_POLL_ATTEMPTS = 5; // ~15s of active checking after a reload

export type ResumeOutcome =
  | { kind: "processing" } // still running after the short poll -- caller re-shows "still running", leaves it in localStorage for the next load
  | { kind: "done"; batchId: string }
  | { kind: "failed"; error: string }
  | { kind: "unknown" } // Redis key expired or never existed -- genuinely indeterminate, never conflated with "failed"
  | { kind: "aborted" }; // page unmounted mid-poll -- nothing left to update

// Polls GET /alumni/upload-status/{attemptId} at a fixed interval for a
// short, bounded window. Does not poll forever: past the ceiling it returns
// "processing" so the caller can show "still running in the background,
// refresh again shortly" and simply leave the attempt in localStorage --
// the next page load tries again from scratch.
export async function resumeUploadStatus(
  attemptId: string,
  signal?: AbortSignal,
): Promise<ResumeOutcome> {
  for (let attempt = 0; attempt < UPLOAD_STATUS_MAX_POLL_ATTEMPTS; attempt++) {
    if (signal?.aborted) return { kind: "aborted" };
    const result = await api.checkUploadStatus(attemptId);
    if (result.status === "done" && result.batch_id) {
      return { kind: "done", batchId: result.batch_id };
    }
    if (result.status === "failed") {
      return { kind: "failed", error: result.error ?? "upload failed" };
    }
    if (result.status === "unknown") return { kind: "unknown" };
    if (signal?.aborted) return { kind: "aborted" };
    await new Promise((resolve) => setTimeout(resolve, UPLOAD_STATUS_POLL_INTERVAL_MS));
  }
  return { kind: "processing" };
}

export type PendingUploadAttempt = {
  attemptId: string;
  filenames: string[];
  kind: "bulk" | "bulk-zip" | "add";
  // Date.now() at the moment the request was fired -- display-only (e.g. a
  // future "started 3 min ago"), never compared against the server's TTL
  // clock, so no correctness risk if the two clocks disagree.
  startedAt: number;
};

const STORAGE_KEY = "alumni_pending_uploads";

// Accepted limitation: this is localStorage, so it's scoped to one
// browser/device. An upload started on one machine has nothing to resume
// from on another -- the second device only ever sees the batch once it's
// genuinely visible via the real pending/stored lists, with no "still
// processing" signal in the meantime. Not fixed here; the server-side
// Redis record this is polling is the actual source of truth regardless.
function readPendingAttempts(): PendingUploadAttempt[] {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writePendingAttempts(attempts: PendingUploadAttempt[]): void {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(attempts));
}

export function listPendingAttempts(): PendingUploadAttempt[] {
  return readPendingAttempts();
}

export function recordAttemptStart(attempt: PendingUploadAttempt): void {
  writePendingAttempts([...readPendingAttempts(), attempt]);
}

export function recordAttemptSettled(attemptId: string): void {
  writePendingAttempts(readPendingAttempts().filter((a) => a.attemptId !== attemptId));
}
