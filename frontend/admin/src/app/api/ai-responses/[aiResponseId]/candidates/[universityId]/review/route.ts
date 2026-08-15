import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Per-university approve/flag (2026-08-16): replaces the old whole-response
// .../ai-responses/[aiResponseId]/review route -- see admin-session.ts's own
// docstring for the real per-user RBAC system this still runs on. Gated on
// 'leads:review' specifically on the backend side.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function PATCH(
  request: Request,
  { params }: { params: Promise<{ aiResponseId: string; universityId: string }> },
) {
  const { aiResponseId, universityId } = await params;
  const body = await request.text();
  const response = await fetch(
    `${API_URL}/admin/ai-responses/${aiResponseId}/candidates/${encodeURIComponent(universityId)}/review`,
    {
      method: "PATCH",
      headers: { ...(await adminSessionHeaders()), "Content-Type": "application/json" },
      body,
      cache: "no-store",
    },
  );
  const responseBody = await response.text();
  return new NextResponse(responseBody, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
