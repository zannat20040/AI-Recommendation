"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type RecordListItem } from "@/lib/api";
import { IconCheck, IconAlert, IconChevronDown } from "@/components/icons";
import { StudentProfileModal } from "@/components/StudentProfileModal";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

// Design pass (2026-08-02): visual redesign only -- every value below is
// real data from the same GET /admin/records / GET /admin/submissions/{id}
// endpoints already wired up; nothing here is placeholder/mock content.

function StatPill({
  label,
  count,
  dotColor,
  tintBg,
  tintBorder,
  tintText,
}: {
  label: string;
  count: number;
  dotColor?: string;
  tintBg?: string;
  tintBorder?: string;
  tintText?: string;
}) {
  return (
    <div
      className={`flex items-center gap-2 rounded-card border px-4 py-2.5 ${tintBg ?? "bg-surface"} ${tintBorder ?? "border-line"}`}
    >
      {dotColor && <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotColor}`} />}
      <span className={`font-display text-[15px] font-extrabold ${tintText ?? "text-ink"}`} style={OUTFIT}>
        {count}
      </span>
      <span className={`text-xs font-semibold ${tintText ? tintText : "text-ink-muted"}`}>{label}</span>
    </div>
  );
}

function statusDotColor(reviewStatus: string | null) {
  if (reviewStatus === "approved") return "bg-brand";
  if (reviewStatus === "flagged") return "bg-status-red";
  return "bg-ink-muted";
}

function ReviewBadge({ reviewStatus, label }: { reviewStatus: string | null; label: string }) {
  const styles =
    reviewStatus === "approved"
      ? "border-brand/30 bg-brand/10 text-brand-tint"
      : reviewStatus === "flagged"
        ? "border-status-red/30 bg-status-red/10 text-status-red-tint"
        : "border-line bg-transparent text-ink-muted";
  return (
    <span
      className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 py-1 text-[11px] font-bold ${styles}`}
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusDotColor(reviewStatus)}`} />
      {label}
    </span>
  );
}

// RECOMMENDATION-only content -- opening_message, each candidate
// (confidence_label/justification), closing_advice, data_quality_note,
// improvement_advice, Approve/Flag. Zero student profile data -- that's
// StudentProfileModal's job, a completely separate surface below.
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
    <div className="border-t border-line px-6 py-6">
      <p className="text-[11.5px] font-semibold text-ink-muted">
        {new Date(record.created_at).toLocaleString()} · {record.path_label}
      </p>

      {record.data_quality_note && (
        <div className="mt-4 rounded-card border border-status-amber/30 bg-status-amber/10 p-3.5">
          <p className="text-[11px] font-bold uppercase tracking-wide text-health-amber">
            Data quality note
          </p>
          <p className="mt-1 text-sm text-ink">{record.data_quality_note}</p>
        </div>
      )}

      {record.opening_message && (
        <p className="mt-4 text-sm font-medium leading-relaxed text-ink/80">
          {record.opening_message}
        </p>
      )}

      {record.ranked_candidates.length > 0 && (
        <div className="mt-4 flex flex-col gap-2.5">
          {record.ranked_candidates.map((c, i) => (
            <div key={i} className="rounded-card bg-paper px-4.5 py-4">
              <div className="mb-1.5 flex items-center justify-between gap-2.5">
                <span className="font-display text-[14px] font-bold text-ink" style={OUTFIT}>
                  {c.rank}. {c.university_name}
                </span>
                <span
                  className={`shrink-0 whitespace-nowrap text-[11px] font-bold ${
                    c.meets_threshold ? "text-brand-tint" : "text-health-amber"
                  }`}
                >
                  {c.confidence_label}
                </span>
              </div>
              <p className="mb-1.5 text-[10.5px] font-semibold uppercase tracking-wide text-ink-muted/50">
                {c.source_label}
              </p>
              {c.justification && (
                <p className="text-[12.5px] leading-relaxed text-ink-muted">{c.justification}</p>
              )}
            </div>
          ))}
        </div>
      )}

      {record.closing_advice && (
        <p className="mt-4.5 text-[13px] leading-relaxed text-ink-muted">{record.closing_advice}</p>
      )}

      {record.improvement_advice && (
        <div className="mt-4 rounded-card border border-primary/30 bg-primary/5 p-3.5">
          <p className="text-[11px] font-bold uppercase tracking-wide text-primary-tint">
            Advisor note
          </p>
          <p className="mt-1 text-sm text-ink-muted">{record.improvement_advice}</p>
        </div>
      )}

      <div className="mt-5 flex justify-end gap-2.5">
        <button
          type="button"
          disabled={pending}
          onClick={() => review("flagged")}
          className="flex items-center gap-1.5 rounded-badge border border-status-red/30 bg-transparent px-4.5 py-2.5 text-[12.5px] font-bold text-status-red outline-none hover:bg-status-red/10 focus-visible:ring-2 focus-visible:ring-status-red disabled:opacity-50"
        >
          <IconAlert className="h-3.5 w-3.5" />
          Flag
        </button>
        <button
          type="button"
          disabled={pending}
          onClick={() => review("approved")}
          className="flex items-center gap-1.5 rounded-badge bg-primary px-4.5 py-2.5 text-[12.5px] font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
        >
          <IconCheck className="h-3.5 w-3.5" />
          Approve
        </button>
      </div>
    </div>
  );
}

// The collapsed row -- name, timestamp, review-status badge, an expand
// toggle (recommendation content, inline), and a SEPARATE "View profile"
// button (student data, its own modal). Two distinct surfaces on the
// same row, never merged.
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
    <div
      className={`overflow-hidden rounded-[16px] border bg-surface transition-colors ${
        expanded ? "border-primary/35" : "border-line"
      }`}
    >
      <div className="flex items-center gap-3.5 px-5 py-4">
        <button
          type="button"
          onClick={onToggleExpand}
          className="flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-badge bg-primary/15 text-primary-tint outline-none"
        >
          <IconChevronDown
            className={`h-3 w-3 transition-transform ${expanded ? "rotate-0" : "-rotate-90"}`}
          />
        </button>
        <button
          type="button"
          onClick={onToggleExpand}
          className="flex min-w-0 flex-1 flex-wrap items-center gap-2.5 text-left outline-none"
        >
          <span className="font-display text-[14.5px] font-bold text-ink" style={OUTFIT}>
            {record.name}
          </span>
          <span className="h-1 w-1 shrink-0 rounded-full bg-line" />
          <span className="font-mono text-xs font-semibold text-ink-muted/70">
            {new Date(record.created_at).toLocaleString()}
          </span>
        </button>
        <ReviewBadge reviewStatus={record.review_status} label={record.review_status_label} />
        <button
          type="button"
          onClick={onOpenProfile}
          className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-badge border border-primary/30 bg-primary/10 px-4 py-2.5 text-xs font-bold text-primary-tint outline-none hover:border-primary hover:bg-primary/20 focus-visible:ring-2 focus-visible:ring-primary"
        >
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
          View profile
        </button>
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

  const stats = useMemo(() => {
    const list = records ?? [];
    return {
      total: list.length,
      unreviewed: list.filter((r) => r.review_status === null).length,
      approved: list.filter((r) => r.review_status === "approved").length,
      flagged: list.filter((r) => r.review_status === "flagged").length,
    };
  }, [records]);

  return (
    <main className="mx-auto max-w-[1080px] px-6 py-10">
      <div className="text-[11px] font-bold uppercase tracking-[2px] text-brand">
        Quality control
      </div>
      <h1 className="mt-2 font-display text-[30px] font-extrabold tracking-tight text-ink" style={OUTFIT}>
        Student records
      </h1>
      <p className="mt-2 max-w-160 text-sm font-medium text-ink-muted">
        Every AI recommendation we&apos;ve generated, kept here so it can be verified before it&apos;s
        trusted or reused. A student who retried gets multiple records, each reviewable on its own
        — expand one to check its reasoning, or view the profile it was based on.
      </p>

      {records && records.length > 0 && (
        <div className="mt-5 flex flex-wrap gap-2.5">
          <StatPill label="total records" count={stats.total} />
          <StatPill
            label="unreviewed"
            count={stats.unreviewed}
            dotColor="bg-ink-muted"
            tintBg="bg-ink/5"
            tintBorder="border-line"
          />
          <StatPill
            label="approved"
            count={stats.approved}
            dotColor="bg-brand"
            tintBg="bg-brand/10"
            tintBorder="border-brand/25"
            tintText="text-brand-tint"
          />
          <StatPill
            label="flagged"
            count={stats.flagged}
            dotColor="bg-status-red"
            tintBg="bg-status-red/10"
            tintBorder="border-status-red/25"
            tintText="text-status-red-tint"
          />
        </div>
      )}

      {error && <p className="mt-4 text-sm text-status-red">{error}</p>}
      {!records && !error && <p className="mt-6 text-sm text-ink-muted">Loading…</p>}
      {records && records.length === 0 && (
        <p className="mt-6 text-sm text-ink-muted">No records yet.</p>
      )}

      {records && records.length > 0 && (
        <div className="mt-6 flex flex-col gap-3">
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
