import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Streams the real original file's bytes straight through, forwarding the
// backend's real Content-Type/Content-Disposition so the browser downloads
// it with its real filename, exactly as if it had hit the backend directly.
// 2026-08-03: moved off the shared secret onto the real per-user RBAC
// system -- see admin-session.ts's own docstring.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET(
  request: Request,
  { params }: { params: Promise<{ submissionId: string; documentId: string }> },
) {
  const { submissionId, documentId } = await params;
  const response = await fetch(
    `${API_URL}/admin/submissions/${submissionId}/documents/${documentId}`,
    { headers: await adminSessionHeaders(), cache: "no-store" },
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
