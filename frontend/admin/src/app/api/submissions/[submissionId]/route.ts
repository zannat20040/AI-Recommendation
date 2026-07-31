import { NextResponse } from "next/server";

// Same server-side-only proxy reasoning as ../route.ts.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ submissionId: string }> },
) {
  const { submissionId } = await params;
  const response = await fetch(`${API_URL}/admin/submissions/${submissionId}`, {
    headers: { "X-Shared-Secret": CRM_SHARED_SECRET },
    cache: "no-store",
  });
  const body = await response.text();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
