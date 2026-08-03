import { NextResponse } from "next/server";

import { cookieIsSecure, SESSION_COOKIE_NAME } from "@/lib/admin-session";

// Server-side only -- the browser never sees the real session_token value
// from the backend's response. This route calls the backend's
// POST /admin-auth/login server-to-server, then sets the token as an
// HttpOnly cookie scoped to THIS app's own origin (admin.example.com) --
// browser JS can never read it, only route handlers here can, same trust
// model CRM_SHARED_SECRET already established.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const SESSION_MAX_AGE_SECONDS = 24 * 60 * 60; // matches admin_auth.py's SESSION_TTL_SECONDS

export async function POST(request: Request): Promise<NextResponse> {
  const body = await request.text();
  const backendResponse = await fetch(`${API_URL}/admin-auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
  });
  const data: unknown = await backendResponse.json().catch(() => null);

  if (!backendResponse.ok) {
    return NextResponse.json(data ?? { detail: "login failed" }, { status: backendResponse.status });
  }

  const { session_token, email, role_id } = data as {
    session_token: string;
    email: string;
    role_id: string;
  };
  const response = NextResponse.json({ email, role_id });
  response.cookies.set(SESSION_COOKIE_NAME, session_token, {
    httpOnly: true,
    secure: cookieIsSecure(request),
    sameSite: "lax",
    path: "/",
    maxAge: SESSION_MAX_AGE_SECONDS,
  });
  return response;
}
