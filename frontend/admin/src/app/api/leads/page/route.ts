import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy for GET /admin/leads/page -- one server-side page of the
// Leads list (paging, tab/priority/date/search filtering, tab counts and
// headline stats are all computed by the backend). Same RBAC-session proxy
// pattern as ../route.ts; the query string is forwarded untouched.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET(request: Request) {
  const url = new URL(request.url);
  const response = await fetch(`${API_URL}/admin/leads/page${url.search}`, {
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
