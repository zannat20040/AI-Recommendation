"use client";

import { useEffect, useState } from "react";
import { ApiError, api, type SubmissionDetail } from "@/lib/api";
import { IconX } from "@/components/icons";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

function ProfileField({ label, value }: { label: string; value: string | null }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-line/60 py-4 last:border-b-0">
      <span className="whitespace-nowrap text-sm font-medium text-ink-muted">{label}</span>
      {value ? (
        <span className="text-right text-[15px] font-bold text-ink">{value}</span>
      ) : (
        <span className="text-right text-[15px] font-medium italic text-ink-muted/50">
          Not provided
        </span>
      )}
    </div>
  );
}

// STUDENT-DATA-only panel -- every field the student could have answered,
// one per line, WITH its label, "Not provided" explicit rather than
// silently omitted. Fetches the full SubmissionDetail on open. Shared
// between /records and /leads (extracted 2026-08-01, reuse per feature
// spec -- /records itself is otherwise untouched) -- only needs
// name/submission_id from whichever list-item shape the caller has.
export function StudentProfileModal({
  record,
  onClose,
}: {
  record: { name: string; submission_id: string };
  onClose: () => void;
}) {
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

  const numberOrNull = (n: number | null | undefined) =>
    n === null || n === undefined ? null : String(n);
  const listOrNull = (items: string[] | undefined) =>
    items && items.length > 0 ? items.join(", ") : null;
  const boolOrNull = (b: boolean | null | undefined) =>
    b === null || b === undefined ? null : b ? "Yes" : "No";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/65 p-6 backdrop-blur-[3px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-160 rounded-[20px] border border-primary/25 bg-surface shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-line/70 px-8 py-6">
          <div className="font-display text-[19px] font-bold text-primary-tint" style={OUTFIT}>
            {record.name}&apos;s submitted profile
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap text-[13px] font-semibold text-ink-muted outline-none hover:text-ink"
          >
            <IconX className="h-4 w-4" />
            close
          </button>
        </div>

        <div className="max-h-[75vh] overflow-y-auto px-8 py-2">
          {error && <p className="py-4 text-sm text-status-red">{error}</p>}
          {!detail && !error && <p className="py-4 text-sm text-ink-muted">Loading…</p>}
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
