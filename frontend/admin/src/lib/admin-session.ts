import { cookies } from "next/headers";

// Shared by every server-side proxy route that calls a require_permission-
// gated backend endpoint (universities/alumni/pdfs, and admin_submissions_router
// -- /admin/records, /admin/leads, /admin/submissions*, /admin/ai-responses*).
// The session cookie is HttpOnly (set only by src/app/api/login/route.ts) --
// browser JS can never read it, only this server-side code can, same trust
// model CRM_SHARED_SECRET already established (a credential only the
// Next.js server itself is allowed to hold and forward).
export const SESSION_COOKIE_NAME = "admin_session";

export async function adminSessionHeaders(): Promise<Record<string, string>> {
  const store = await cookies();
  const token = store.get(SESSION_COOKIE_NAME)?.value;
  // No cookie -- forward with no session header rather than guessing; the
  // backend's own require_permission gate returns a real 401, which is the
  // correct signal (not logged in), not something this proxy should paper
  // over or special-case.
  return token ? { "X-Admin-Session": token } : {};
}

// x-forwarded-proto is set by nginx (see nginx.conf) -- the real, current
// production deployment is plain HTTP (no TLS yet, a known, documented gap
// in DEPLOY.md), so a hardcoded `secure: true` would silently make the
// login cookie never get set on the actual live system. This adapts
// automatically once TLS is added later, with no code change needed.
export function cookieIsSecure(request: Request): boolean {
  return request.headers.get("x-forwarded-proto") === "https";
}
