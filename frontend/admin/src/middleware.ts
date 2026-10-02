import { NextRequest, NextResponse } from "next/server";

import { SESSION_COOKIE_NAME } from "@/lib/admin-session";

// Coarse, cheap presence-only check -- redirects to /login when the
// session cookie is simply absent. This is a UX convenience, NOT the real
// security boundary: it never validates the token against Redis (that
// would mean a round-trip on every single page navigation), so a stale or
// forged cookie value still sails through this check. The backend's own
// require_permission (app.core.admin_auth) is the actual, sole source of
// truth for every real data call -- this middleware just avoids showing a
// logged-out user a blank/broken page full of failed requests.
//
// api/ is excluded from the matcher below (not just an isPublic entry) --
// real bug, 2026-08-03: Next.js caps the body of any request that passes
// through middleware at experimental.middlewareClientMaxBodySize (10MB
// default), regardless of whether the middleware function itself reads the
// body. A PDF/alumni-document upload over 10MB was silently truncated en
// route to src/app/api/backend/[...path]/route.ts, so the backend's
// multipart parser found a cut-off body and reported a confusing "file
// field missing" 422 instead of either succeeding or hitting the backend's
// own real 25MB limit cleanly. Page routes still need the redirect UX
// above; /api/* never did (a fetch() call from an already-loaded page has
// no use for an HTML redirect response anyway -- the backend's own 401 is
// what api.ts's error handling actually expects), so excluding it here
// fixes the truncation at its root rather than just raising the cap.
export function middleware(request: NextRequest): NextResponse {
  const { pathname } = request.nextUrl;
  const isPublic =
    pathname === "/login" ||
    pathname === "/reset-password" ||
    pathname === "/forgot-password" ||
    pathname === "/favicon.ico";
  if (isPublic) {
    return NextResponse.next();
  }
  const hasSession = request.cookies.has(SESSION_COOKIE_NAME);
  if (!hasSession) {
    const loginUrl = new URL("/login", request.url);
    return NextResponse.redirect(loginUrl);
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"],
};
