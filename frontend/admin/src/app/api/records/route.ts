import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy ONLY (Phase 2, admin record-visibility plan, renamed
// from /leads 2026-08-01). 2026-08-03: /admin/records moved off the shared
// secret onto the real per-user RBAC system (app.core.admin_auth) -- see
// admin-session.ts's own docstring.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET() {
  const response = await fetch(`${API_URL}/admin/records`, {
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
