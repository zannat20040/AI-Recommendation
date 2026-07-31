import { NextResponse } from "next/server";

// Server-side proxy ONLY (Phase 2, admin lead-visibility plan) -- same
// reasoning as ../submissions/route.ts: /admin/leads on the real backend
// is gated by a static shared secret that must never reach the browser.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

export async function GET() {
  const response = await fetch(`${API_URL}/admin/leads`, {
    headers: { "X-Shared-Secret": CRM_SHARED_SECRET },
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
