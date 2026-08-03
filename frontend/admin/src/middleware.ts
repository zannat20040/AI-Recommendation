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
export function middleware(request: NextRequest): NextResponse {
  const { pathname } = request.nextUrl;
  const isPublic =
    pathname === "/login" ||
    pathname.startsWith("/api/login") ||
    pathname.startsWith("/api/logout") ||
    pathname.startsWith("/_next") ||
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
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
