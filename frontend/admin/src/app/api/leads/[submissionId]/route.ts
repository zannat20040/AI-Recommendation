import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy ONLY. Delete Lead -- gated by the real per-user RBAC
// system (leads:delete specifically) on the backend side -- see
// admin-session.ts's own docstring.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function DELETE(
  request: Request,
  { params }: { params: Promise<{ submissionId: string }> },
) {
  const { submissionId } = await params;
  const response = await fetch(`${API_URL}/admin/leads/${submissionId}`, {
    method: "DELETE",
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
