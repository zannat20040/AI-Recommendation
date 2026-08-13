import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// A real R2-stored document (2026-08-06 on) makes the backend return a
// real 307 to the object's own R2 URL, not bytes -- redirect: "manual" is
// required to see that: fetch's own default (redirect: "follow") would
// otherwise silently resolve it SERVER-SIDE and re-serve R2's bytes as this
// route's own 200, which is exactly what happened before this fix (real,
// confirmed 2026-08-06 investigation -- the backend really was returning
// 307, this proxy was just invisibly following it, so the browser never
// actually talked to R2 directly the way that 307 intended). Node's
// server-side fetch gives a fully readable status + Location header with
// redirect: "manual" (confirmed via a real test against the running
// backend) -- NOT the opaque, unreadable response a BROWSER's fetch gives
// for a cross-origin redirect; that opacity is a browser security policy
// with no server-side equivalent here.
//
// A legacy local://-stored document (uploaded before the R2 switch) still
// gets its bytes streamed straight through below, forwarding the backend's
// real Content-Type/Content-Disposition so the browser downloads it with
// its real filename, exactly as if it had hit the backend directly.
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
    { headers: await adminSessionHeaders(), cache: "no-store", redirect: "manual" },
  );
  if (response.status >= 300 && response.status < 400) {
    const location = response.headers.get("location");
    if (location) {
      return NextResponse.redirect(location, response.status);
    }
  }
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
