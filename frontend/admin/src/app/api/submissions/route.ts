import { NextResponse } from "next/server";

// Server-side proxy ONLY (2026-07-31) -- /admin/submissions on the real
// backend is gated by a static shared secret that must never reach the
// browser (see app/api/routes/student_submissions.py's own docstring).
// This route runs in Node.js, reads the secret from a private (non-
// NEXT_PUBLIC_) env var, and is the only thing allowed to know it.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

export async function GET() {
  const response = await fetch(`${API_URL}/admin/submissions`, {
    headers: { "X-Shared-Secret": CRM_SHARED_SECRET },
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
