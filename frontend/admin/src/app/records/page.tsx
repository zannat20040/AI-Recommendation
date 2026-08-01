"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type RecordListItem, type SubmissionDetail } from "@/lib/api";
import { IconCheck, IconAlert, IconChevronDown, IconEye, IconX } from "@/components/icons";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

function ReviewBadge({ reviewStatus, label }: { reviewStatus: string | null; label: string }) {
  if (reviewStatus === "approved") {
    return (
      <span className="rounded-badge border border-status-green-line bg-status-green-bg px-2 py-0.5 text-xs font-medium text-status-green">
        {label}
      </span>
    );
  }
  if (reviewStatus === "flagged") {
    return (
      <span className="rounded-badge border border-status-red-line bg-status-red-bg px-2 py-0.5 text-xs font-medium text-status-red">
        {label}
      </span>
    );
  }
  return (
    <span className="rounded-badge border border-line px-2 py-0.5 text-xs font-medium text-ink-muted">
      {label}
    </span>
  );
}

// Fix B (2026-08-01): the RECOMMENDATION-only content -- opening_message,
// each candidate (confidence_label/justification), closing_advice,
// data_quality_note, improvement_advice, Approve/Flag. Deliberately no
// student profile data anywhere in here -- that's the "View profile"
// modal's job, a completely separate surface (see StudentProfileModal
// below). Rendered inline when a row is expanded, not in a modal.
function RecommendationPanel({
  record,
  onReviewed,
}: {
  record: RecordListItem;
  onReviewed: (aiResponseId: number, reviewStatus: string, reviewStatusLabel: string) => void;
}) {
  const [pending, setPending] = useState(false);

  const review = useCallback(
    async (status: "approved" | "flagged") => {
      setPending(true);
      try {
        const result = await api.reviewAiResponse(record.ai_response_id, status);
        onReviewed(
          record.ai_response_id,
          result.review_status ?? status,
          result.review_status_label,
        );
        toast.success(
          status === "approved"
            ? `Recommendation for ${record.name} approved.`
            : `Recommendation for ${record.name} flagged.`,
        );
      } catch (exc) {
        toast.error(exc instanceof ApiError ? exc.message : String(exc));
      } finally {
        setPending(false);
      }
    },
    [record.ai_response_id, record.name, onReviewed],
  );

  return (
    <div className="border-t border-line bg-surface-subtle px-4 py-4">
      <p className="text-xs text-ink-muted">
        {new Date(record.created_at).toLocaleString()} · {record.path_label}
      </p>

      {record.data_quality_note && (
        <div className="mt-3 rounded-lg border border-status-amber-line bg-status-amber-bg p-3">
          <p className="text-xs font-bold uppercase tracking-wide text-status-amber">
            Data quality note
          </p>
          <p className="mt-1 text-sm text-ink">{record.data_quality_note}</p>
        </div>
      )}

      {record.opening_message && <p className="mt-3 text-sm text-ink">{record.opening_message}</p>}

      {record.ranked_candidates.length > 0 && (
        <ul className="mt-3 space-y-2">
          {record.ranked_candidates.map((c, i) => (
            <li
              key={i}
              className="rounded-badge border border-line bg-surface px-3 py-2 text-sm"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-ink">
                  {c.rank}. {c.university_name}
                </span>
                <span
                  className={
                    c.meets_threshold
                      ? "shrink-0 text-xs font-medium text-status-green"
                      : "shrink-0 text-xs text-status-amber"
                  }
                >
                  {c.confidence_label}
                </span>
              </div>
              <p className="mt-0.5 text-[11px] font-semibold uppercase tracking-wide text-ink-muted/60">
                {c.source_label}
              </p>
              {c.justification && (
                <p className="mt-1 text-xs text-ink-muted">{c.justification}</p>
              )}
            </li>
          ))}
        </ul>
      )}

      {record.closing_advice && (
        <p className="mt-3 text-sm text-ink-muted">{record.closing_advice}</p>
      )}

      {record.improvement_advice && (
        <div className="mt-3 rounded-lg border border-primary/30 bg-primary/5 p-3">
          <p className="text-xs font-bold uppercase tracking-wide text-primary">Advisor note</p>
          <p className="mt-1 text-sm text-ink-muted">{record.improvement_advice}</p>
        </div>
      )}

      <div className="mt-4 flex justify-end gap-2 border-t border-line/60 pt-3">
        <button
          type="button"
          disabled={pending}
          onClick={() => review("flagged")}
          className="flex items-center gap-1.5 rounded-badge border border-status-red-line px-3 py-1.5 text-xs font-medium text-status-red outline-none hover:bg-status-red-bg focus-visible:ring-2 focus-visible:ring-status-red disabled:opacity-50"
        >
          <IconAlert className="h-3.5 w-3.5" />
          Flag
        </button>
        <button
          type="button"
          disabled={pending}
          onClick={() => review("approved")}
          className="flex items-center gap-1.5 rounded-badge bg-primary px-3 py-1.5 text-xs font-medium text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
        >
          <IconCheck className="h-3.5 w-3.5" />
          Approve
        </button>
      </div>
    </div>
  );
}

function ProfileField({ label, value }: { label: string; value: string | null }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line/60 py-2 text-sm last:border-b-0">
      <span className="font-medium text-ink-muted">{label}</span>
      {value ? (
        <span className="text-right text-ink">{value}</span>
      ) : (
        <span className="text-right italic text-ink-muted/60">Not provided</span>
      )}
    </div>
  );
}

// Fix B: the STUDENT-DATA-only panel -- every field the student could
// have answered, one per line, WITH its label, "Not provided" shown
// explicitly rather than silently omitted. This is a separate surface
// from RecommendationPanel above -- no recommendation content here at
// all, so a counsellor can judge whether the AI's recommendation was
// actually appropriate for what the student really said. Reuses the
// EXACT modal shell already established by alumni/page.tsx's
// ReviewModal. Fetches the full SubmissionDetail on open (same
// fetch-on-open pattern as /submissions page's DocumentsPanel) since
// RecordListItem itself only carries a few profile fields, not the
// full real set stored on student_submissions.
function StudentProfileModal({ record, onClose }: { record: RecordListItem; onClose: () => void }) {
  const [detail, setDetail] = useState<SubmissionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .getSubmission(record.submission_id)
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((exc) => {
        if (!cancelled) setError(exc instanceof ApiError ? exc.message : String(exc));
      });
    return () => {
      cancelled = true;
    };
  }, [record.submission_id]);

  const numberOrNull = (n: number | null | undefined) => (n === null || n === undefined ? null : String(n));
  const listOrNull = (items: string[] | undefined) => (items && items.length > 0 ? items.join(", ") : null);
  const boolOrNull = (b: boolean | null | undefined) => (b === null || b === undefined ? null : b ? "Yes" : "No");

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 p-5 backdrop-blur-[3px] sm:items-center">
      <div className="w-full max-w-140 rounded-[20px] border border-line/60 bg-surface shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-line/60 px-7 py-5.5">
          <div>
            <div className="text-[17px] font-bold text-primary-tint" style={OUTFIT}>
              {record.name}&apos;s submitted profile
            </div>
            <p className="mt-1.5 text-xs font-medium text-ink-muted">{record.email}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap text-[13px] font-semibold text-ink-muted outline-none hover:text-white"
          >
            <IconX className="h-3.5 w-3.5" />
            close
          </button>
        </div>

        <div className="max-h-[70vh] overflow-y-auto px-7 py-5">
          {error && <p className="text-sm text-status-red">{error}</p>}
          {!detail && !error && <p className="text-sm text-ink-muted">Loading…</p>}
          {detail && (
            <div>
              <ProfileField label="Previous major" value={detail.previous_major} />
              <ProfileField label="Previous degree level" value={detail.previous_degree_level} />
              <ProfileField label="CGPA" value={numberOrNull(detail.cgpa)} />
              <ProfileField label="Grade descriptor" value={detail.grade_descriptor} />
              <ProfileField label="English test type" value={detail.english_test_type} />
              <ProfileField
                label="English test score"
                value={numberOrNull(detail.english_test_score)}
              />
              <ProfileField
                label="Work experience (years)"
                value={numberOrNull(detail.work_experience_years)}
              />
              <ProfileField label="Work experience field" value={null} />
              <ProfileField label="Nationality" value={detail.nationality} />
              <ProfileField
                label="Current residence country"
                value={detail.current_residence_country}
              />
              <ProfileField
                label="Budget (annual GBP)"
                value={numberOrNull(detail.budget_annual_gbp)}
              />
              <ProfileField label="Desired degree level" value={detail.desired_degree_level} />
              <ProfileField label="Desired course" value={detail.desired_course} />
              <ProfileField
                label="Preferred countries"
                value={listOrNull(detail.preferred_countries)}
              />
              <ProfileField
                label="Scholarship required"
                value={boolOrNull(detail.scholarship_required)}
              />
              <ProfileField
                label="Visa rejection history"
                value={listOrNull(detail.visa_rejection_history)}
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// Fix B: the collapsed row -- name, email, review-status badge, an
// expand toggle (recommendation content, inline), and a SEPARATE "View
// profile" button (student data, its own modal). Two distinct surfaces
// on the same row, never merged.
function RecordRow({
  record,
  expanded,
  onToggleExpand,
  onOpenProfile,
  onReviewed,
}: {
  record: RecordListItem;
  expanded: boolean;
  onToggleExpand: () => void;
  onOpenProfile: () => void;
  onReviewed: (aiResponseId: number, reviewStatus: string, reviewStatusLabel: string) => void;
}) {
  return (
    <div className="overflow-hidden rounded-card border border-line bg-surface">
      <div className="flex items-center justify-between gap-3 px-4 py-3">
        <button
          type="button"
          onClick={onToggleExpand}
          className="flex min-w-0 flex-1 items-center gap-2 text-left outline-none"
        >
          <IconChevronDown
            className={`h-3.5 w-3.5 shrink-0 text-ink-muted transition-transform ${expanded ? "rotate-180" : ""}`}
          />
          <p className="truncate font-medium text-ink">
            {record.name} <span className="font-normal text-ink-muted">— {record.email}</span>
          </p>
        </button>
        <div className="flex shrink-0 items-center gap-3">
          <ReviewBadge reviewStatus={record.review_status} label={record.review_status_label} />
          <button
            type="button"
            onClick={onOpenProfile}
            className="flex items-center gap-1.5 rounded-badge border border-line px-3 py-1.5 text-xs font-semibold text-ink outline-none hover:bg-surface-subtle focus-visible:ring-2 focus-visible:ring-primary"
          >
            <IconEye className="h-3.5 w-3.5" />
            View profile
          </button>
        </div>
      </div>
      {expanded && <RecommendationPanel record={record} onReviewed={onReviewed} />}
    </div>
  );
}

export default function RecordsPage() {
  const [records, setRecords] = useState<RecordListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [profileRecord, setProfileRecord] = useState<RecordListItem | null>(null);

  const load = useCallback(() => {
    setError(null);
    api
      .listRecords()
      .then(setRecords)
      .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleReviewed = useCallback(
    (aiResponseId: number, reviewStatus: string, reviewStatusLabel: string) => {
      setRecords((prev) =>
        prev
          ? prev.map((r) =>
              r.ai_response_id === aiResponseId
                ? { ...r, review_status: reviewStatus, review_status_label: reviewStatusLabel }
                : r,
            )
          : prev,
      );
    },
    [],
  );

  return (
    <main className="mx-auto max-w-4xl px-6 py-10">
      <h1 className="font-display text-3xl text-ink">Student Records</h1>
      <p className="mt-1 text-sm text-ink-muted">
        Every stored AI recommendation -- a student who retried gets multiple records, each
        reviewable on its own. Expand a record for its recommendation, or view its full submitted
        profile separately.
      </p>

      {error && <p className="mt-4 text-sm text-status-red">{error}</p>}
      {!records && !error && <p className="mt-6 text-sm text-ink-muted">Loading…</p>}
      {records && records.length === 0 && (
        <p className="mt-6 text-sm text-ink-muted">No records yet.</p>
      )}

      {records && records.length > 0 && (
        <div className="mt-6 space-y-2">
          {records.map((record) => (
            <RecordRow
              key={record.ai_response_id}
              record={record}
              expanded={expandedId === record.ai_response_id}
              onToggleExpand={() =>
                setExpandedId((prev) => (prev === record.ai_response_id ? null : record.ai_response_id))
              }
              onOpenProfile={() => setProfileRecord(record)}
              onReviewed={handleReviewed}
            />
          ))}
        </div>
      )}

      {profileRecord && (
        <StudentProfileModal record={profileRecord} onClose={() => setProfileRecord(null)} />
      )}
    </main>
  );
}
