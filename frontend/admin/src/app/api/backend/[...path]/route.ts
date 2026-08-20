import { NextResponse } from "next/server";

import { adminSessionHeaders } from "@/lib/admin-session";

// Server-side proxy for EVERY backend call this admin panel makes that isn't
// already one of the dedicated proxy routes under src/app/api/ (submissions,
// records, leads, ai-responses). universities.py/alumni.py/pdfs.py --
// 2026-08-03: moved off require_shared_secret onto the real per-user RBAC
// system (app.core.admin_auth) -- see admin-session.ts's own docstring.
// Browser JS can never safely hold this session token either, so lib/api.ts's
// request() calls this same-origin catch-all instead of the real backend
// directly -- this route is the only thing that attaches it, server-side.
//
// A single catch-all (rather than one dedicated route per backend endpoint,
// the existing pattern for submissions/records/leads) was chosen deliberately:
// universities.py/alumni.py/pdfs.py alone expose ~30 distinct endpoints, and a
// generic byte-for-byte passthrough (method, query string, body, Content-Type
// all forwarded unchanged) can't miss one the way hand-writing 30 near-
// identical files could.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

async function proxy(request: Request, path: string[]): Promise<NextResponse> {
  const url = new URL(request.url);
  const target = `${API_URL}/${path.join("/")}${url.search}`;
  const contentType = request.headers.get("content-type");
  const hasBody = !["GET", "HEAD"].includes(request.method);

  const response = await fetch(target, {
    method: request.method,
    headers: {
      ...(contentType ? { "Content-Type": contentType } : {}),
      ...(await adminSessionHeaders()),
    },
    // Raw bytes passthrough (not re-parsed as JSON/FormData) so a multipart
    // upload's exact boundary survives unchanged -- PDF/alumni-document
    // uploads go through this same route.
    body: hasBody ? await request.arrayBuffer() : undefined,
  });

  const body = await response.arrayBuffer();
  // The Fetch spec forbids a body on a null-body status (204/205/304) --
  // constructing a Response/NextResponse with one throws, even an empty
  // ArrayBuffer. Every backend delete endpoint until now returned a small
  // 200 report body instead of a bare 204, so this never came up.
  const isNullBodyStatus = [204, 205, 304].includes(response.status);
  const contentDisposition = response.headers.get("content-disposition");
  return new NextResponse(isNullBodyStatus ? null : body, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("content-type") ?? "application/json",
      // Course-PDF download endpoints set this for the real filename (course
      // name/intake, university name) -- everything else this proxy serves
      // is JSON with no meaningful Content-Disposition, so passing it
      // through unconditionally is safe.
      ...(contentDisposition ? { "Content-Disposition": contentDisposition } : {}),
    },
  });
}

type RouteContext = { params: Promise<{ path: string[] }> };

async function handle(request: Request, context: RouteContext): Promise<NextResponse> {
  const { path } = await context.params;
  return proxy(request, path);
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const PUT = handle;
export const DELETE = handle;
