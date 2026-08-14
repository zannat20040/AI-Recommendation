import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy for GET /admin/leads/export -- a real text/csv response
// with Content-Disposition: attachment, not JSON, so this can't reuse
// api/leads/route.ts's own GET (that one hardcodes
// "Content-Type: application/json"). Same binary-passthrough technique as
// api/backend/[...path]/route.ts and the sibling
// api/submissions/[submissionId]/documents/[documentId]/route.ts (also a
// real file response) -- forwards Content-Type AND Content-Disposition so
// the browser downloads it with the real server-computed filename, instead
// of re-deriving one client-side.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function GET(request: Request) {
  const url = new URL(request.url);
  const response = await fetch(`${API_URL}/admin/leads/export${url.search}`, {
    headers: await adminSessionHeaders(),
    cache: "no-store",
  });
  const body = await response.arrayBuffer();
  const headers = new Headers();
  const contentType = response.headers.get("content-type");
  const contentDisposition = response.headers.get("content-disposition");
  if (contentType) headers.set("Content-Type", contentType);
  if (contentDisposition) headers.set("Content-Disposition", contentDisposition);
  return new NextResponse(body, { status: response.status, headers });
}
