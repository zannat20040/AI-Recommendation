"use client";

import { Fragment, useCallback, useEffect, useState } from "react";
import { ApiError, api, type SubmissionDetail, type SubmissionSummary } from "@/lib/api";

function StatusBadge({ submission }: { submission: SubmissionSummary }) {
  if (submission.counsellor_verified) {
    return (
      <span className="rounded-badge border border-status-green-line bg-status-green-bg px-2 py-0.5 text-xs font-medium text-status-green">
        Verified
      </span>
    );
  }
  if (submission.stale) {
    return (
      <span className="rounded-badge border border-status-amber-line bg-status-amber-bg px-2 py-0.5 text-xs font-medium text-status-amber">
        Stale
      </span>
    );
  }
  return (
    <span className="rounded-badge border border-line px-2 py-0.5 text-xs font-medium text-ink-muted">
      Unverified
    </span>
  );
}

function DocumentsPanel({ submissionId }: { submissionId: string }) {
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
    <ul className="space-y-1.5 py-2">
      {detail.documents.map((doc) => (
        <li
          key={doc.document_id}
          className="flex items-center justify-between rounded-badge border border-line bg-surface-subtle px-3 py-2 text-sm"
        >
          <div className="min-w-0">
            <p className="truncate text-ink">{doc.original_filename}</p>
            {doc.extraction_error && (
              <p className="truncate text-xs text-status-red">{doc.extraction_error}</p>
            )}
          </div>
          <a
            href={`/api/submissions/${submissionId}/documents/${doc.document_id}`}
            className="ml-3 shrink-0 font-medium text-brand hover:text-brand-tint"
          >
            Download
          </a>
        </li>
      ))}
    </ul>
  );
}

export default function SubmissionsPage() {
  const [submissions, setSubmissions] = useState<SubmissionSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api
      .listSubmissions()
      .then(setSubmissions)
      .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <main className="mx-auto max-w-4xl px-6 py-10">
      <h1 className="font-display text-3xl text-ink">Student Submissions</h1>
      <p className="mt-1 text-sm text-ink-muted">
        Document-upload flow only -- real uploaded files, downloadable below. The chat-only flow
        collects no documents.
      </p>

      {error && <p className="mt-4 text-sm text-status-red">{error}</p>}
      {!submissions && !error && <p className="mt-6 text-sm text-ink-muted">Loading…</p>}

      {submissions && submissions.length === 0 && (
        <p className="mt-6 text-sm text-ink-muted">No submissions yet.</p>
      )}

      {submissions && submissions.length > 0 && (
        <div className="mt-6 overflow-hidden rounded-card border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-surface text-xs uppercase tracking-wide text-ink-muted">
              <tr>
                <th className="px-4 py-3 font-medium">Name</th>
                <th className="px-4 py-3 font-medium">Email</th>
                <th className="px-4 py-3 font-medium">Submitted</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium"></th>
              </tr>
            </thead>
            <tbody>
              {submissions.map((s) => (
                <Fragment key={s.submission_id}>
                  <tr className="border-t border-line">
                    <td className="px-4 py-3 text-ink">{s.name}</td>
                    <td className="px-4 py-3 text-ink-muted">{s.email}</td>
                    <td className="px-4 py-3 text-ink-muted">
                      {new Date(s.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge submission={s} />
                    </td>
                    <td className="px-4 py-3 text-right">
                      <button
                        type="button"
                        className="font-medium text-brand hover:text-brand-tint"
                        onClick={() =>
                          setExpanded(expanded === s.submission_id ? null : s.submission_id)
                        }
                      >
                        {expanded === s.submission_id ? "Hide documents" : "Show documents"}
                      </button>
                    </td>
                  </tr>
                  {expanded === s.submission_id && (
                    <tr className="border-t border-line bg-surface-subtle">
                      <td colSpan={5} className="px-4">
                        <DocumentsPanel submissionId={s.submission_id} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
