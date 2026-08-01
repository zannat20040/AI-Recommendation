import { NextResponse } from "next/server";

// Server-side proxy for EVERY backend call this admin panel makes that isn't
// already one of the dedicated proxy routes under src/app/api/ (submissions,
// records, leads, ai-responses). Those routes hit backend endpoints that were
// ALREADY gated by require_shared_secret; universities.py/alumni.py/pdfs.py
// were not, until the pre-deploy security fix added the same gate there too
// (docs/roadmap.md). Browser JS can never safely hold this secret (see
// app/core/auth.py's own docstring), so lib/api.ts's request() now calls this
// same-origin catch-all instead of the real backend directly -- this route is
// the only thing that attaches it, server-side.
//
// A single catch-all (rather than one dedicated route per backend endpoint,
// the existing pattern for submissions/records/leads) was chosen deliberately:
// universities.py/alumni.py/pdfs.py alone expose ~30 distinct endpoints, and a
// generic byte-for-byte passthrough (method, query string, body, Content-Type
// all forwarded unchanged) can't miss one the way hand-writing 30 near-
// identical files could.
const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const CRM_SHARED_SECRET = process.env.CRM_SHARED_SECRET ?? "";

async function proxy(request: Request, path: string[]): Promise<NextResponse> {
  const url = new URL(request.url);
  const target = `${API_URL}/${path.join("/")}${url.search}`;
  const contentType = request.headers.get("content-type");
  const hasBody = !["GET", "HEAD"].includes(request.method);

  const response = await fetch(target, {
    method: request.method,
    headers: {
      ...(contentType ? { "Content-Type": contentType } : {}),
      "X-Shared-Secret": CRM_SHARED_SECRET,
    },
    // Raw bytes passthrough (not re-parsed as JSON/FormData) so a multipart
    // upload's exact boundary survives unchanged -- PDF/alumni-document
    // uploads go through this same route.
    body: hasBody ? await request.arrayBuffer() : undefined,
  });

  const body = await response.arrayBuffer();
  return new NextResponse(body, {
    status: response.status,
    headers: { "Content-Type": response.headers.get("content-type") ?? "application/json" },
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
