"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type LeadListItem } from "@/lib/api";
import { DocumentsPanel } from "@/components/DocumentsPanel";
import { StudentProfileModal } from "@/components/StudentProfileModal";
import { IconChevronDown } from "@/components/icons";

const OUTFIT = { fontFamily: "var(--font-outfit), sans-serif" } as const;

function statusDotColor(reviewStatus: string | null) {
  if (reviewStatus === "approved") return "bg-brand";
  if (reviewStatus === "flagged") return "bg-status-red";
  return "bg-ink-muted";
}

function StatusBadge({ reviewStatus, label }: { reviewStatus: string | null; label: string }) {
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

function PriorityBadge({ priority, label }: { priority: string | null; label: string }) {
  const styles =
    priority === "high"
      ? "border-status-amber/30 bg-status-amber/10 text-health-amber"
      : "border-line bg-transparent text-ink-muted";
  return (
    <span
      className={`flex shrink-0 items-center whitespace-nowrap rounded-full border px-3 py-1 text-[11px] font-bold ${styles}`}
    >
      {label} priority
    </span>
  );
}

function SuggestedUniversities({ names }: { names: string[] }) {
  if (names.length === 0) {
    return <p className="mt-2 text-[12.5px] font-medium italic text-ink-muted/60">No suggestion</p>;
  }
  return (
    <p className="mt-2 text-[12.5px] font-medium text-ink-muted">
      Suggested: {names.join(", ")}
    </p>
  );
}

function LeadRow({
  lead,
  documentsExpanded,
  onToggleDocuments,
  onOpenProfile,
}: {
  lead: LeadListItem;
  documentsExpanded: boolean;
  onToggleDocuments: () => void;
  onOpenProfile: () => void;
}) {
  return (
    <div className="overflow-hidden rounded-[16px] border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-3.5 px-5 py-4">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="font-display text-[14.5px] font-bold text-ink" style={OUTFIT}>
              {lead.name}
            </span>
            <StatusBadge reviewStatus={lead.review_status} label={lead.review_status_label} />
            <PriorityBadge priority={lead.priority} label={lead.priority_label} />
          </div>
          <p className="mt-1 truncate text-[12.5px] font-medium text-ink-muted">
            {lead.email} · {lead.phone}
          </p>
          <SuggestedUniversities names={lead.suggested_universities} />
        </div>
        <div className="flex shrink-0 items-center gap-2.5">
          <button
            type="button"
            onClick={onOpenProfile}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-badge border border-primary/30 bg-primary/10 px-4 py-2.5 text-xs font-bold text-primary-tint outline-none hover:border-primary hover:bg-primary/20 focus-visible:ring-2 focus-visible:ring-primary"
          >
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
            View profile
          </button>
          <button
            type="button"
            onClick={onToggleDocuments}
            className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-badge border border-line bg-transparent px-4 py-2.5 text-xs font-bold text-ink-muted outline-none hover:border-primary/30 hover:text-ink"
          >
            See documents
            <IconChevronDown
              className={`h-3 w-3 transition-transform ${documentsExpanded ? "rotate-0" : "-rotate-90"}`}
            />
          </button>
        </div>
      </div>
      {documentsExpanded && (
        <div className="border-t border-line px-6 py-3">
          <DocumentsPanel submissionId={lead.submission_id} />
        </div>
      )}
    </div>
  );
}

export default function LeadsPage() {
  const [leads, setLeads] = useState<LeadListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedDocumentsFor, setExpandedDocumentsFor] = useState<string | null>(null);
  const [profileLead, setProfileLead] = useState<LeadListItem | null>(null);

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

  return (
    <main className="mx-auto max-w-[1080px] px-6 py-10">
      <div className="text-[11px] font-bold uppercase tracking-[2px] text-brand">
        Lead management
      </div>
      <h1 className="mt-2 font-display text-[30px] font-extrabold tracking-tight text-ink" style={OUTFIT}>
        Leads
      </h1>
      <p className="mt-2 max-w-160 text-sm font-medium text-ink-muted">
        Every student who&apos;s reached out, one row each, with their most recent recommendation
        and whether they&apos;d like a counsellor to follow up directly.
      </p>

      {error && <p className="mt-4 text-sm text-status-red">{error}</p>}
      {!leads && !error && <p className="mt-6 text-sm text-ink-muted">Loading…</p>}
      {leads && leads.length === 0 && <p className="mt-6 text-sm text-ink-muted">No leads yet.</p>}

      {leads && leads.length > 0 && (
        <div className="mt-6 flex flex-col gap-3">
          {leads.map((lead) => (
            <LeadRow
              key={lead.submission_id}
              lead={lead}
              documentsExpanded={expandedDocumentsFor === lead.submission_id}
              onToggleDocuments={() =>
                setExpandedDocumentsFor((prev) =>
                  prev === lead.submission_id ? null : lead.submission_id,
                )
              }
              onOpenProfile={() => setProfileLead(lead)}
            />
          ))}
        </div>
      )}

      {profileLead && (
        <StudentProfileModal record={profileLead} onClose={() => setProfileLead(null)} />
      )}
    </main>
  );
}
