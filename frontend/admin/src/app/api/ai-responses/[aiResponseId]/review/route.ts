import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// 2026-08-03: /admin/ai-responses/*/review moved off the shared secret
// onto the real per-user RBAC system -- see admin-session.ts's own
// docstring. Gated on 'leads:review' specifically on the backend side.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function PATCH(
  request: Request,
  { params }: { params: Promise<{ aiResponseId: string }> },
) {
  const { aiResponseId } = await params;
  const body = await request.text();
  const response = await fetch(`${API_URL}/admin/ai-responses/${aiResponseId}/review`, {
    method: "PATCH",
    headers: { ...(await adminSessionHeaders()), "Content-Type": "application/json" },
    body,
    cache: "no-store",
  });
  const responseBody = await response.text();
  return new NextResponse(responseBody, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
