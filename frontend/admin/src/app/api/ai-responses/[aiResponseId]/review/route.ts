import { NextResponse } from "next/server";

// Same server-side-only proxy reasoning as ../../submissions/route.ts.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

export async function PATCH(
  request: Request,
  { params }: { params: Promise<{ aiResponseId: string }> },
) {
  const { aiResponseId } = await params;
  const body = await request.text();
  const response = await fetch(`${API_URL}/admin/ai-responses/${aiResponseId}/review`, {
    method: "PATCH",
    headers: { "X-Shared-Secret": CRM_SHARED_SECRET, "Content-Type": "application/json" },
    body,
    cache: "no-store",
  });
  const responseBody = await response.text();
  return new NextResponse(responseBody, {
    status: response.status,
    headers: { "Content-Type": "application/json" },
  });
}
