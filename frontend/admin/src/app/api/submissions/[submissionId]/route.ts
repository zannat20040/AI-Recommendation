import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// 2026-08-03: /admin/submissions/* moved off the shared secret onto the
// real per-user RBAC system -- see admin-session.ts's own docstring.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ submissionId: string }> },
) {
  const { submissionId } = await params;
  const response = await fetch(`${API_URL}/admin/submissions/${submissionId}`, {
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
