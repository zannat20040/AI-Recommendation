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
    <div style={{ border: "1px solid #E4E7EF", borderRadius: "10px", background: "#FBFCFE", padding: "14px 16px" }}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: "12px" }}>
        <span style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>
          Uploaded documents
        </span>
        {detail && (
          <span style={{ fontSize: "12px", color: "#7D8799" }}>
            {detail.documents.length} file{detail.documents.length === 1 ? "" : "s"} uploaded
          </span>
        )}
      </div>

      {loading && <p style={{ margin: "10px 0 0", fontSize: "13px", color: "#7D8799" }}>Loading documents…</p>}
      {error && <p style={{ margin: "10px 0 0", fontSize: "13px", color: "#C51739" }}>{error}</p>}
      {detail && detail.documents.length === 0 && (
        <p style={{ margin: "10px 0 0", fontSize: "13px", color: "#7D8799" }}>No documents uploaded for this submission.</p>
      )}

      {detail && detail.documents.length > 0 && (
        <ul style={{ listStyle: "none", margin: "10px 0 0", padding: 0 }}>
          {detail.documents.map((doc, i) => {
            const size = formatFileSize(doc.file_size_bytes);
            return (
              <li
                key={doc.document_id}
                style={{
                  display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px",
                  padding: "10px 0", borderTop: i === 0 ? "none" : "1px solid #EEF0F5",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
                  <FileIcon color="#4A5567" />
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: "13px", fontWeight: 500, color: "#0C1730", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                      {doc.original_filename}
                    </div>
                    {doc.extraction_error && (
                      <div style={{ marginTop: "2px", fontSize: "11.5px", color: "#C51739" }}>{doc.extraction_error}</div>
                    )}
                  </div>
                  {size && <span style={{ flex: "0 0 auto", fontSize: "12px", color: "#9AA3B2" }}>{size}</span>}
                </div>
                <a
                  href={`/api/submissions/${submissionId}/documents/${doc.document_id}`}
                  style={{
                    display: "inline-flex", alignItems: "center", gap: "6px", flex: "0 0 auto",
                    height: "28px", padding: "0 11px", borderRadius: "6px", border: "1px solid #E4E7EF",
                    background: "#fff", color: "#4A5567", fontFamily: "var(--font-sans)", fontSize: "12px",
                    fontWeight: 600, whiteSpace: "nowrap",
                  }}
                  className="hover:bg-[#F1F3F8] hover:text-[#101B33]"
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
