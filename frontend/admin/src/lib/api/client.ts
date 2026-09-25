import { z } from "zod";

// Thrown for every non-2xx response. `reasons` is populated only when the
// backend's `detail` is a structured {reasons, message} object (e.g. the
// alumni required-field gate) — a fallback display path for the rare case
// where a frontend-side gate was bypassed or disagrees with the backend.
//
// `taskId`/`elapsedSeconds` are populated only for a scrape/cutover lock
// conflict (409) — real fix (2026-08-05) for a bare "already running" 409
// giving zero indication of whether the in-flight run just started or has
// been going for 25 minutes. `taskId` lets the caller poll getTaskStatus for
// real live resolution instead of leaving the user at a dead-end error.
export class ApiError extends Error {
  reasons?: string[];
  taskId?: string | null;
  elapsedSeconds?: number | null;
  constructor(
    message: string,
    reasons?: string[],
    lockConflict?: { taskId: string | null; elapsedSeconds: number | null },
  ) {
    super(message);
    this.reasons = reasons;
    this.taskId = lockConflict?.taskId;
    this.elapsedSeconds = lockConflict?.elapsedSeconds;
  }
}

// Pre-deploy security fix: universities.py/alumni.py/pdfs.py are now gated by
// the same require_shared_secret dependency student_submissions.py already
// used (docs/roadmap.md) -- that secret must never reach the browser, so this
// no longer hits NEXT_PUBLIC_API_URL directly. src/app/api/backend/[...path]
// is a same-origin, server-side catch-all proxy that attaches the secret and
// forwards to the real backend, the same reasoning requestLocal() below
// already applies to submissions/records/leads.
export async function request<T>(
  schema: z.ZodType<T>,
  path: string,
  init?: RequestInit,
): Promise<T> {
  // FormData bodies set their own multipart Content-Type (with boundary)
  const isForm = init?.body instanceof FormData;
  const response = await fetch(`/api/backend${path}`, {
    ...init,
    headers: isForm
      ? init?.headers
      : { "Content-Type": "application/json", ...init?.headers },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const rawDetail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    if (typeof rawDetail === "string") {
      throw new ApiError(rawDetail);
    }
    if (
      rawDetail !== null &&
      typeof rawDetail === "object" &&
      "message" in rawDetail &&
      typeof (rawDetail as { message: unknown }).message === "string"
    ) {
      const rawReasons = (rawDetail as { reasons?: unknown }).reasons;
      const reasons = Array.isArray(rawReasons)
        ? rawReasons.filter((r): r is string => typeof r === "string")
        : undefined;
      const rawTaskId = (rawDetail as { task_id?: unknown }).task_id;
      const rawElapsed = (rawDetail as { elapsed_seconds?: unknown }).elapsed_seconds;
      const lockConflict =
        "task_id" in rawDetail
          ? {
              taskId: typeof rawTaskId === "string" ? rawTaskId : null,
              elapsedSeconds: typeof rawElapsed === "number" ? rawElapsed : null,
            }
          : undefined;
      throw new ApiError((rawDetail as { message: string }).message, reasons, lockConflict);
    }
    throw new ApiError(`${response.status} ${response.statusText}`);
  }
  return schema.parse(body);
}

// student_submissions (2026-07-31): the real backend routes for this data
// (/admin/submissions*) are gated by the same static shared secret that must
// NEVER reach the browser (see app/api/routes/student_submissions.py's own
// docstring). These hit this Next.js app's OWN dedicated server-side proxy
// routes (src/app/api/submissions/...), which attach the secret server-side
// and are the only thing allowed to know it -- same reasoning request()
// above now applies via the generic src/app/api/backend/[...path] proxy,
// just via one-route-per-endpoint instead of a catch-all (predates that
// generic proxy, no need to migrate an already-working, already-tested path).
// requestLocal fetches a same-origin, relative path -- no API_URL prefix.
// Optional `init` (e.g. a PATCH with a JSON body) forwards straight to
// fetch, same as request()'s own init parameter.
export async function requestLocal<T>(schema: z.ZodType<T>, path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const rawDetail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    throw new ApiError(typeof rawDetail === "string" ? rawDetail : `${response.status} ${response.statusText}`);
  }
  return schema.parse(body);
}

function parseFilenameFromContentDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const starMatch = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (starMatch) {
    try {
      return decodeURIComponent(starMatch[1]);
    } catch {
      // malformed percent-encoding -- fall through to the plain form below
    }
  }
  const plainMatch = header.match(/filename="([^"]*)"/i);
  return plainMatch ? plainMatch[1] : fallback;
}

// Non-JSON downloads (PDF/ZIP/CSV) bypass request()'s schema-parse flow
// entirely -- same-origin proxy path, real filename recovered from
// Content-Disposition (the proxy route forwards it specifically for this).
export async function downloadFile(
  path: string,
  fallbackFilename: string,
): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(`/api/backend${path}`);
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail =
      body !== null && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : undefined;
    throw new ApiError(typeof detail === "string" ? detail : `${response.status} ${response.statusText}`);
  }
  const blob = await response.blob();
  const filename = parseFilenameFromContentDisposition(
    response.headers.get("content-disposition"),
    fallbackFilename,
  );
  return { blob, filename };
}
