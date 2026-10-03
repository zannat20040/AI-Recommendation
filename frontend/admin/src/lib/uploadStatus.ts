import { api } from "./api";

// Same fixed-interval, bounded-attempts, never-poll-forever philosophy as
// pollTask.ts. bulk_upload/add_documents are still synchronous (small/fast
// enough not to need this); bulk-upload-zip is NOT (2026-10) -- its real
// OCR/redaction/LLM work runs in a background Celery task, reported
// through this same short-lived Redis key (app/services/upload_status.py)
// the "resumed after a reload" case already polled. resumeUploadStatus
// itself is unchanged (still a short, bounded window); watchUploadUntilSettled
// below just calls it repeatedly for a much longer ceiling, for the zip
// upload's new PRIMARY wait, not only the after-reload fallback.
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

// 40 rounds x resumeUploadStatus's own ~15s window = ~10 minutes -- matches
// the generous budget nginx.conf (proxy_read_timeout 600s) and llm.py
// (TOTAL_CALL_DEADLINE_SECONDS, times a batch's real document count) were
// both given this same session, for the same real zip-upload-timeout
// incident. Past this ceiling, the attempt is left exactly where
// resumeUploadStatus always left it on its own "processing" result --
// still in localStorage, picked up by the existing after-reload resume
// flow whenever the admin next loads this page -- genuinely nothing is
// lost, this just stops actively watching it from THIS page load.
const WATCH_MAX_ROUNDS = 40;

export async function watchUploadUntilSettled(
  attemptId: string,
  signal?: AbortSignal,
): Promise<ResumeOutcome> {
  for (let round = 0; round < WATCH_MAX_ROUNDS; round++) {
    const outcome = await resumeUploadStatus(attemptId, signal);
    if (outcome.kind !== "processing") return outcome;
  }
  return { kind: "processing" };
}

export type PendingUploadAttempt = {
  attemptId: string;
  filenames: string[];
  kind: "bulk-zip" | "add";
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
