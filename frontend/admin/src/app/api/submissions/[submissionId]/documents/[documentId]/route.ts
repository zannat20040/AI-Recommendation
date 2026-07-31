import { NextResponse } from "next/server";

// Same server-side-only proxy reasoning as ../../route.ts -- streams the
// real original file's bytes straight through, forwarding the backend's
// real Content-Type/Content-Disposition so the browser downloads it with
// its real filename, exactly as if it had hit the backend directly.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ submissionId: string; documentId: string }> },
) {
  const { submissionId, documentId } = await params;
  const response = await fetch(
    `${API_URL}/admin/submissions/${submissionId}/documents/${documentId}`,
    { headers: { "X-Shared-Secret": CRM_SHARED_SECRET }, cache: "no-store" },
  );
  if (!response.ok) {
    const body = await response.text();
    return new NextResponse(body, {
      status: response.status,
      headers: { "Content-Type": "application/json" },
    });
  }
  const data = await response.arrayBuffer();
  const headers = new Headers();
  const contentType = response.headers.get("content-type");
  const contentDisposition = response.headers.get("content-disposition");
  if (contentType) headers.set("Content-Type", contentType);
  if (contentDisposition) headers.set("Content-Disposition", contentDisposition);
  return new NextResponse(data, { status: 200, headers });
}
