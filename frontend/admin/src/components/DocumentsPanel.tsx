"use client";

import { useEffect, useState } from "react";
import { ApiError, api, type SubmissionDetail } from "@/lib/api";
import { IconDownload } from "@/components/icons";

// Extracted from the (now-removed) /submissions page's own DocumentsPanel
// (Feature 3, 2026-08-01) -- same real mechanism reused as-is: fetches the
// full SubmissionDetail (documents is a field on it, no separate
// "list documents" endpoint), then a plain <a href> per document straight
// to the existing /api/submissions/{id}/documents/{docId} proxy route
// (unchanged, still backed by the real admin_get_document backend route).
export function DocumentsPanel({ submissionId }: { submissionId: string }) {
  const [detail, setDetail] = useState<SubmissionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .getSubmission(submissionId)
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((exc) => {
        if (!cancelled) setError(exc instanceof ApiError ? exc.message : String(exc));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [submissionId]);

  if (loading) return <p className="py-2 text-sm text-ink-muted">Loading documents…</p>;
  if (error) return <p className="py-2 text-sm text-status-red">{error}</p>;
  if (!detail || detail.documents.length === 0) {
    return <p className="py-2 text-sm text-ink-muted">No documents uploaded for this submission.</p>;
  }

  return (
    <ul className="flex flex-col gap-3 py-1">
      {detail.documents.map((doc) => (
        <li
          key={doc.document_id}
          className="flex items-center justify-between gap-3 rounded-2xl bg-surface px-5 py-4"
        >
          <div className="min-w-0">
            <p className="truncate text-sm font-medium text-ink/90">{doc.original_filename}</p>
            {doc.extraction_error && (
              <p className="truncate text-xs text-status-red">{doc.extraction_error}</p>
            )}
          </div>
          <a
            href={`/api/submissions/${submissionId}/documents/${doc.document_id}`}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-brand/40 px-4 py-2 text-sm font-semibold text-brand-tint outline-none hover:bg-brand/10 focus-visible:ring-2 focus-visible:ring-brand"
          >
            <IconDownload className="h-3.5 w-3.5" />
            Download
          </a>
        </li>
      ))}
    </ul>
  );
}
