"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type LeadListItem } from "@/lib/api";

function ReviewBadge({ reviewStatus }: { reviewStatus: string | null }) {
  if (reviewStatus === "approved") {
    return (
      <span className="rounded-badge border border-status-green-line bg-status-green-bg px-2 py-0.5 text-xs font-medium text-status-green">
        Approved
      </span>
    );
  }
  if (reviewStatus === "flagged") {
    return (
      <span className="rounded-badge border border-status-red-line bg-status-red-bg px-2 py-0.5 text-xs font-medium text-status-red">
        Flagged
      </span>
    );
  }
  return (
    <span className="rounded-badge border border-line px-2 py-0.5 text-xs font-medium text-ink-muted">
      Unreviewed
    </span>
  );
}

function LeadCard({
  lead,
  onReviewed,
}: {
  lead: LeadListItem;
  onReviewed: (aiResponseId: number, reviewStatus: string) => void;
}) {
  const [pending, setPending] = useState(false);

  const review = useCallback(
    async (status: "approved" | "flagged") => {
      setPending(true);
      try {
        const result = await api.reviewAiResponse(lead.ai_response_id, status);
        onReviewed(lead.ai_response_id, result.review_status ?? status);
        toast.success(
          status === "approved"
            ? `Recommendation for ${lead.name} approved.`
            : `Recommendation for ${lead.name} flagged.`,
        );
      } catch (exc) {
        toast.error(exc instanceof ApiError ? exc.message : String(exc));
      } finally {
        setPending(false);
      }
    },
    [lead.ai_response_id, lead.name, onReviewed],
  );

  return (
    <div className="rounded-card border border-line bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="font-medium text-ink">
            {lead.name} <span className="font-normal text-ink-muted">— {lead.email}</span>
          </p>
          <p className="mt-0.5 text-xs text-ink-muted">
            {[lead.previous_major, lead.desired_degree_level, lead.desired_course]
              .filter(Boolean)
              .join(" → ") || "No profile summary available"}
          </p>
          <p className="mt-0.5 text-xs text-ink-muted">
            {new Date(lead.created_at).toLocaleString()} · path: {lead.path}
          </p>
        </div>
        <ReviewBadge reviewStatus={lead.review_status} />
      </div>

      {lead.opening_message && (
        <p className="mt-3 text-sm text-ink">{lead.opening_message}</p>
      )}

      {lead.ranked_candidates.length > 0 && (
        <ul className="mt-3 space-y-1.5">
          {lead.ranked_candidates.map((c, i) => (
            <li
              key={i}
              className="rounded-badge border border-line bg-surface-subtle px-3 py-2 text-sm"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-ink">
                  {c.rank}. {c.university_name}
                </span>
                {!c.meets_threshold && (
                  <span className="shrink-0 text-xs text-status-amber">below threshold</span>
                )}
              </div>
              {c.justification && (
                <p className="mt-1 text-xs text-ink-muted">{c.justification}</p>
              )}
            </li>
          ))}
        </ul>
      )}

      {lead.closing_advice && (
        <p className="mt-3 text-sm text-ink-muted">{lead.closing_advice}</p>
      )}

      <div className="mt-4 flex justify-end gap-2">
        <button
          type="button"
          disabled={pending}
          onClick={() => review("flagged")}
          className="rounded-badge border border-status-red-line px-3 py-1.5 text-xs font-medium text-status-red outline-none hover:bg-status-red-bg focus-visible:ring-2 focus-visible:ring-status-red disabled:opacity-50"
        >
          Flag
        </button>
        <button
          type="button"
          disabled={pending}
          onClick={() => review("approved")}
          className="rounded-badge bg-primary px-3 py-1.5 text-xs font-medium text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary disabled:opacity-50"
        >
          Approve
        </button>
      </div>
    </div>
  );
}

export default function LeadsPage() {
  const [leads, setLeads] = useState<LeadListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api
      .listLeads()
      .then(setLeads)
      .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleReviewed = useCallback((aiResponseId: number, reviewStatus: string) => {
    setLeads((prev) =>
      prev
        ? prev.map((l) => (l.ai_response_id === aiResponseId ? { ...l, review_status: reviewStatus } : l))
        : prev,
    );
  }, []);

  return (
    <main className="mx-auto max-w-4xl px-6 py-10">
      <h1 className="font-display text-3xl text-ink">Leads</h1>
      <p className="mt-1 text-sm text-ink-muted">
        Every stored AI recommendation, one card per response -- a lead who retried gets multiple
        cards, each reviewable on its own.
      </p>

      {error && <p className="mt-4 text-sm text-status-red">{error}</p>}
      {!leads && !error && <p className="mt-6 text-sm text-ink-muted">Loading…</p>}
      {leads && leads.length === 0 && (
        <p className="mt-6 text-sm text-ink-muted">No leads yet.</p>
      )}

      {leads && leads.length > 0 && (
        <div className="mt-6 space-y-4">
          {leads.map((lead) => (
            <LeadCard key={lead.ai_response_id} lead={lead} onReviewed={handleReviewed} />
          ))}
        </div>
      )}
    </main>
  );
}
