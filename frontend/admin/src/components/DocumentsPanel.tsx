"use client";

import { useEffect, useState } from "react";
import { ApiError, api, type SubmissionDetail } from "@/lib/api";

// Extracted from the (now-removed) /submissions page's own DocumentsPanel
// (Feature 3, 2026-08-01) -- same real mechanism reused as-is: fetches the
// full SubmissionDetail (documents is a field on it, no separate
// "list documents" endpoint), then a plain <a href> per document straight
// to the existing /api/submissions/{id}/documents/{docId} proxy route
// (unchanged, still backed by the real admin_get_document backend route).
// Restyled 2026-08-06 to match /leads' own light "Editorial" inline-style
// convention (not the dark-token Tailwind classes it had before).

function formatFileSize(bytes: number | null): string | null {
  if (bytes === null) return null;
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${(bytes / 1000).toFixed(bytes < 10_000 ? 1 : 0)} kB`;
  return `${(bytes / 1_000_000).toFixed(bytes < 10_000_000 ? 1 : 0)} MB`;
}

function FileIcon({ color }: { color: string }) {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      <path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7Z"></path>
      <path d="M14 2v5h5"></path>
    </svg>
  );
}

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

  return (
    <div className="border border-line rounded-badge bg-surface-subtle py-3.5 px-4">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">
          Uploaded documents
        </span>
        {detail && (
          <span className="text-[12px] text-ink-faint">
            {detail.documents.length} file{detail.documents.length === 1 ? "" : "s"} uploaded
          </span>
        )}
      </div>

      {loading && <p className="mt-2.5 text-[13px] text-ink-faint">Loading documents…</p>}
      {error && <p className="mt-2.5 text-[13px] text-[#C51739]">{error}</p>}
      {detail && detail.documents.length === 0 && (
        <p className="mt-2.5 text-[13px] text-ink-faint">No documents uploaded for this submission.</p>
      )}

      {detail && detail.documents.length > 0 && (
        <ul className="list-none mt-2.5 p-0">
          {detail.documents.map((doc, i) => {
            const size = formatFileSize(doc.file_size_bytes);
            return (
              <li
                key={doc.document_id}
                className={`flex items-center justify-between gap-3 py-2.5 ${i === 0 ? "border-t-0" : "border-t border-t-[#EEF0F5]"}`}
              >
                <div className="flex items-center gap-2.5 min-w-0">
                  <FileIcon color="#4A5567" />
                  <div className="min-w-0">
                    <div className="text-[13px] font-medium text-ink-strong whitespace-nowrap overflow-hidden text-ellipsis">
                      {doc.original_filename}
                    </div>
                    {doc.extraction_error && (
                      <div className="mt-0.5 text-[11.5px] text-[#C51739]">{doc.extraction_error}</div>
                    )}
                  </div>
                  {size && <span className="flex-none text-[12px] text-ink-subtle">{size}</span>}
                </div>
                <a
                  href={`/api/submissions/${submissionId}/documents/${doc.document_id}`}
                  className="inline-flex items-center gap-1.5 flex-none h-7 px-2.75 rounded-md border border-line bg-surface text-ink-nav font-sans text-[12px] font-semibold whitespace-nowrap hover:bg-hover-subtle hover:text-ink"
                >
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path></svg>
                  Download
                </a>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
