import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy ONLY (Feature 2, 2026-08-01). 2026-08-03: /admin/leads
// moved off the shared secret onto the real per-user RBAC system -- see
// admin-session.ts's own docstring.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET() {
  const response = await fetch(`${API_URL}/admin/leads`, {
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
