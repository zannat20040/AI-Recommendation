"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type LeadListItem } from "@/lib/api";
import { DocumentsPanel } from "@/components/DocumentsPanel";
import { StudentProfileModal } from "@/components/StudentProfileModal";
import { SkeletonListRow, SkeletonStatCards, SkeletonToolbar } from "@/components/skeletons/Skeleton";
import { IconChevronDown, IconTrash } from "@/components/icons";
import { confirmAction } from "@/lib/confirmAction";
import { usePermissions } from "@/lib/permissions-context";

type TabKey = "all" | "unreviewed" | "approved" | "flagged";

const PER_PAGE = 10;

// Literal class strings (not built from a template expression) for the
// same static-scanning reason as similar per-item lookup tables elsewhere
// in this codebase (e.g. the Universities list page's INDEX_ACCENTS) --
// picked by index at render time, but the strings themselves are real,
// literal Tailwind classes that appear verbatim in this file.
const AVATAR_PAIRS = [
  { bg: "bg-[#DDE5F4]", fg: "text-primary" },
  { bg: "bg-[#E4E0F7]", fg: "text-[#5B3FBF]" },
  { bg: "bg-[#DCEFE6]", fg: "text-status-green" },
  { bg: "bg-[#F6E4DC]", fg: "text-[#A2542C]" },
] as const;

// Literal per-status classes, same reasoning as the equivalent statusInfo
// on /records -- #C51739 (flagged) and #94A0B4/#5E6A7D (unreviewed) have
// no matching design token.
function statusInfo(lead: LeadListItem) {
  if (lead.review_status === "approved") return { label: lead.review_status_label, dotClassName: "bg-status-green-dot", colorClassName: "text-status-green" };
  if (lead.review_status === "flagged") return { label: lead.review_status_label, dotClassName: "bg-status-red", colorClassName: "text-[#C51739]" };
  return { label: "Unreviewed", dotClassName: "bg-[#94A0B4]", colorClassName: "text-[#5E6A7D]" };
}

// "low" and null (not yet reviewed) map onto the same token -- only two
// real display tiers exist, no backend value ever produces "medium".
function priorityInfo(priority: string | null) {
  if (priority === "high") return { label: "High", fgClassName: "text-[#B4791A]", bgClassName: "bg-[rgba(217,145,32,.12)]" };
  return { label: "Low", fgClassName: "text-ink-faint", bgClassName: "bg-paper" };
}

export default function LeadsPage() {
  const { permissionKeys } = usePermissions();
  const canDelete = permissionKeys?.includes("leads:delete") ?? false;
  const [leads, setLeads] = useState<LeadListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [expandedDocumentsFor, setExpandedDocumentsFor] = useState<string | null>(null);
  const [profileLead, setProfileLead] = useState<LeadListItem | null>(null);
  const [tab, setTab] = useState<TabKey>("all");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<"created_at" | "priority">("created_at");
  const [priorityFilter, setPriorityFilter] = useState<"all" | "high" | "low">("all");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [page, setPage] = useState(1);
  // Matches Sidebar.tsx's own real breakpoints/widths exactly (2026-10
  // fix, same as alumni/page.tsx): below 640 the sidebar is a toggled
  // overlay with ZERO permanent layout width, not just narrow-vs-full.
  const [sidebarOffsetClass, setSidebarOffsetClass] = useState("left-62.5");

  useEffect(() => {
    function sync() {
      const width = window.innerWidth;
      setSidebarOffsetClass(width < 640 ? "left-0" : width < 940 ? "left-17.5" : "left-62.5");
    }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  const load = useCallback(() => {
    setError(null);
    api
      .listLeads()
      .then(setLeads)
      .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)));
  }, []);

  useEffect(() => { load(); }, [load]);

  function handleDelete(lead: LeadListItem) {
    confirmAction({
      description: `Permanently delete ${lead.name}'s lead? This removes their profile, recommendations, AI responses, documents, and any approved-recommendation records -- including their Pinecone vectors -- and cannot be undone.`,
      confirmLabel: "Delete",
      onConfirm: () => {
        setDeletingId(lead.submission_id);
        api
          .deleteLead(lead.submission_id)
          .then(() => load())
          .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)))
          .finally(() => setDeletingId(null));
      },
    });
  }

  const stats = {
    total: leads?.length ?? 0,
    unreviewed: leads?.filter((l) => l.review_status === null).length ?? 0,
    highPriority: leads?.filter((l) => l.priority === "high").length ?? 0,
    flagged: leads?.filter((l) => l.review_status === "flagged").length ?? 0,
    approved: leads?.filter((l) => l.review_status === "approved").length ?? 0,
  };

  const statCards = [
    { label: "Total leads", value: stats.total, note: "all time", fgClassName: "text-ink-strong" },
    { label: "Awaiting review", value: stats.unreviewed, note: "needs a counsellor", fgClassName: "text-[#B4791A]" },
    { label: "High priority", value: stats.highPriority, note: "follow up today", fgClassName: "text-status-green" },
    { label: "Flagged", value: stats.flagged, note: "excluded from matching", fgClassName: "text-[#C51739]" },
    { label: "Approved", value: stats.approved, note: "trusted for matching", fgClassName: "text-status-green" },
  ];

  const TAB_DEFS: { key: TabKey; label: string }[] = [
    { key: "all", label: "All leads" },
    { key: "unreviewed", label: "Unreviewed" },
    { key: "approved", label: "Approved" },
    // Matches statusInfo() above and the backend's own review_status_label()
    // ("Flagged" means a counsellor marked the AI recommendation wrong/
    // unsuitable -- it has nothing to do with the student being contacted).
    { key: "flagged", label: "Flagged" },
  ];

  function matchesTab(l: LeadListItem, tabKey: TabKey): boolean {
    if (tabKey === "all") return true;
    if (tabKey === "unreviewed") return l.review_status === null;
    return l.review_status === tabKey;
  }

  // Every non-tab filter dimension, AND-combined -- shared by both the
  // displayed list and the per-tab counts below, so a count always answers
  // "how many rows would this tab show right now" rather than drifting from
  // what's actually on screen.
  function matchesNonTabFilters(l: LeadListItem): boolean {
    if (priorityFilter === "high" && l.priority !== "high") return false;
    // "low" filter = low OR null, the same single display tier as
    // priorityInfo()/the existing sort -- never a third "unknown" bucket.
    if (priorityFilter === "low" && l.priority === "high") return false;
    if (dateFrom && new Date(l.created_at) < new Date(`${dateFrom}T00:00:00`)) return false;
    if (dateTo && new Date(l.created_at) > new Date(`${dateTo}T23:59:59.999`)) return false;
    if (search.trim()) {
      const q = search.toLowerCase();
      if (!(l.name + " " + l.email + " " + l.phone).toLowerCase().includes(q)) return false;
    }
    return true;
  }

  const tabs = TAB_DEFS.map((t) => ({
    ...t,
    count: (leads ?? []).filter((l) => matchesTab(l, t.key) && matchesNonTabFilters(l)).length,
  }));

  const filtered = (leads ?? []).filter((l) => matchesTab(l, tab) && matchesNonTabFilters(l));

  // "low" and null (not yet reviewed) rank together as the same second tier,
  // per the priority migration's own intent -- never ranked against each
  // other, only against "high". created_at DESC as a stable secondary sort
  // within a tier (also the backend's own default order, so "created_at"
  // above is a no-op re-sort, not a behavior change).
  const sorted = [...filtered];
  sorted.sort((a, b) => {
    if (sort === "priority") {
      const rank = (p: string | null) => (p === "high" ? 0 : 1);
      const rankDiff = rank(a.priority) - rank(b.priority);
      if (rankDiff !== 0) return rankDiff;
    }
    return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
  });

  const totalPages = Math.max(1, Math.ceil(sorted.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = sorted.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);

  // Full detail + filenames/URLs are now assembled server-side (same
  // tab/priority/date/search filters as matchesTab()/matchesNonTabFilters()
  // above, just computed in SQL instead of in the browser) -- this page no
  // longer builds or holds the CSV itself, it only triggers the download.
  function handleExport() {
    const params = new URLSearchParams({ tab, priority: priorityFilter });
    if (dateFrom) params.set("date_from", dateFrom);
    if (dateTo) params.set("date_to", dateTo);
    if (search.trim()) params.set("search", search.trim());
    window.location.href = `/api/leads/export?${params.toString()}`;
  }

  return (
    <div className="w-full max-w-280 mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      {/* Header + Export */}
      <div className="flex flex-wrap items-start gap-4">
        <div className="flex-[1_1_340px] min-w-65">
          <h1 className="m-0 font-display text-[clamp(23px,3vw,28px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.15]">Leads</h1>
          <p className="mt-1.5 mb-0 text-[13.5px] text-ink-muted max-w-[62ch] text-pretty">
            Every student who has reached out, one row each, with their latest recommendation, the documents they uploaded, and how urgently they need a counsellor.
          </p>
        </div>
        <button
          type="button"
          onClick={handleExport}
          disabled={sorted.length === 0}
          className={`flex-none inline-flex items-center gap-2 h-9 px-3.5 rounded-[7px] border font-sans text-[12.5px] font-semibold whitespace-nowrap ${
            sorted.length === 0
              ? "border-line bg-white text-[#C7CDD9] cursor-not-allowed"
              : "border-[#D6E0F3] bg-[#EEF3FC] text-primary cursor-pointer hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
          }`}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path></svg>
          Export CSV
        </button>
      </div>

      {/* Stats row */}
      {leads && leads.length > 0 && (
        <div className="flex flex-wrap gap-3">
          {statCards.map((s) => (
            <div key={s.label} className="flex-[1_1_170px] bg-white border border-line rounded-xl py-3.25 px-3.75">
              <div className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">{s.label}</div>
              <div className="mt-1.25 flex items-baseline gap-2">
                <span className={`font-display text-[22px] font-bold tracking-[-0.03em] ${s.fgClassName}`}>{s.value}</span>
                <span className="text-[11.5px] text-[#8A93A3]">{s.note}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {error && (
        <div className="py-3.5 px-4 rounded-xl border border-status-red/30 bg-status-red/10 text-status-red-tint text-[13px]">{error}</div>
      )}

      {!leads && !error && (
        <>
          <SkeletonStatCards count={5} />
          <SkeletonToolbar />
          <div className="bg-white border border-line rounded-xl overflow-hidden">
            <div className="flex flex-wrap items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
              <span className="flex-[1_1_260px] min-w-30 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Student</span>
              <span className="flex-[0_1_230px] min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Latest suggestion</span>
              <span className="flex-[0_1_auto] min-w-20 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
              <span className="flex-[0_1_auto] min-w-15 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Priority</span>
              <span className="flex-none ml-auto" />
            </div>
            <ul>
              {Array.from({ length: 6 }).map((_, i) => (
                <SkeletonListRow key={i} actionCount={2} />
              ))}
            </ul>
          </div>
        </>
      )}

      {leads && leads.length === 0 && (
        <div className="bg-white border border-line rounded-xl py-12 px-5 text-center">
          <div className="font-display text-[15px] font-semibold text-ink-strong">No leads yet</div>
        </div>
      )}

      {/* Tabs */}
      {leads && leads.length > 0 && (
        <div className="flex flex-wrap gap-4.5 border-b border-line">
          {tabs.map((t) => (
            <button key={t.key} type="button"
              onClick={() => { setTab(t.key); setPage(1); }}
              className={`border-0 bg-transparent pb-2.75 font-sans text-[13px] cursor-pointer hover:text-[#101B33] ${
                tab === t.key ? "font-semibold text-ink-strong shadow-[inset_0_-2px_0_#17356E]" : "font-medium text-ink-faint shadow-none"
              }`}
            >
              {t.label} <span className="text-[#A7AEBC] font-medium">{t.count}</span>
            </button>
          ))}
        </div>
      )}

      {/* Filter toolbar: priority, date range, sort, search -- all boxed in
          the same style as universities/SearchFilterBar.tsx. */}
      {leads && leads.length > 0 && (
        <div className="flex flex-wrap items-center gap-3">
          <span className="relative inline-block min-w-35 flex-[0_1_170px]">
            <select
              value={priorityFilter}
              onChange={(e) => { setPriorityFilter(e.target.value as typeof priorityFilter); setPage(1); }}
              aria-label="Filter by priority"
              className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
            >
              <option value="all">All priorities</option>
              <option value="high">High only</option>
              <option value="low">Low only</option>
            </select>
            <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
          </span>
          <label className="flex items-center gap-1.5 text-[13px] text-ink-faint">
            From
            <input
              type="date"
              value={dateFrom}
              onChange={(e) => { setDateFrom(e.target.value); setPage(1); }}
              aria-label="Created from date"
              className="h-10.5 rounded-md border border-line bg-surface px-3 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
            />
          </label>
          <label className="flex items-center gap-1.5 text-[13px] text-ink-faint">
            To
            <input
              type="date"
              value={dateTo}
              onChange={(e) => { setDateTo(e.target.value); setPage(1); }}
              aria-label="Created to date"
              className="h-10.5 rounded-md border border-line bg-surface px-3 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
            />
          </label>
          <span className="relative inline-block min-w-35 flex-[0_1_190px]">
            <select
              value={sort}
              onChange={(e) => { setSort(e.target.value as typeof sort); setPage(1); }}
              aria-label="Sort leads"
              className="w-full appearance-none rounded-md border border-line bg-surface py-2.5 pl-3.5 pr-9.5 text-[14px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
            >
              <option value="created_at">Sort: newest first</option>
              <option value="priority">Sort: priority</option>
            </select>
            <IconChevronDown className="pointer-events-none absolute right-3.25 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-placeholder" />
          </span>
          <div className="relative min-w-35 flex-[1_1_200px] ml-auto">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" className="absolute left-3.5 top-1/2 -translate-y-1/2"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
            <input
              value={search}
              onChange={(e) => { setSearch(e.target.value); setPage(1); }}
              placeholder="Search name, email or phone"
              aria-label="Search leads"
              className="h-10.5 w-full rounded-md border border-line bg-surface pl-9.5 pr-3.5 text-[14px] text-ink-black outline-none placeholder:text-ink-placeholder focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
            />
          </div>
        </div>
      )}

      {/* Leads table */}
      {leads && leads.length > 0 && (
        <div className="bg-white border border-line rounded-xl overflow-hidden">
          <div className="flex flex-wrap items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
            <span className="flex-[1_1_260px] min-w-30 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Student</span>
            <span className="flex-[0_1_230px] min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Latest suggestion</span>
            <span className="flex-[0_1_auto] min-w-20 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
            <span className="flex-[0_1_auto] min-w-15 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Priority</span>
            <span className="flex-none ml-auto" />
          </div>

          {sorted.length === 0 ? (
            <div className="py-12 px-5 text-center">
              <div className="font-display text-[15px] font-semibold text-ink-strong">No leads match this filter</div>
              <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab, or adjust the priority/date filters and search.</div>
            </div>
          ) : (
            <ul>
            {paginated.map((lead, i) => {
              const isOpen = expandedDocumentsFor === lead.submission_id;
              const st = statusInfo(lead);
              const prio = priorityInfo(lead.priority);
              const pair = AVATAR_PAIRS[(i + (currentPage - 1) * PER_PAGE) % AVATAR_PAIRS.length];
              const initials = lead.name.split(" ").filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
              const suggestionText = lead.suggested_universities.length > 0 ? lead.suggested_universities.join(", ") : "No suggestion yet";

              return (
                <li key={lead.submission_id} className="border-b border-[#F2F4F8]">
                  <div className="flex flex-wrap items-center gap-3 py-3.5 px-5 hover:bg-surface-subtle">
                    <div className="flex-[1_1_260px] min-w-30 flex items-center gap-2.75">
                      <div className={`h-8 w-8 flex-none rounded-full grid place-items-center text-[11.5px] font-bold ${pair.bg} ${pair.fg}`}>{initials}</div>
                      <div className="min-w-0">
                        <div className="text-[14px] font-semibold text-ink-strong whitespace-nowrap overflow-hidden text-ellipsis">{lead.name}</div>
                        <div className="mt-0.5 text-[12px] text-ink-faint whitespace-nowrap overflow-hidden text-ellipsis">{lead.email} · {lead.phone}</div>
                      </div>
                    </div>
                    <div className={`flex-[0_1_230px] min-w-30 text-[12.5px] leading-[1.45] overflow-hidden text-ellipsis whitespace-nowrap ${
                      lead.suggested_universities.length > 0 ? "text-ink-nav not-italic" : "text-[#A7AEBC] italic"
                    }`}>
                      {suggestionText}
                    </div>
                    <div className="flex-none">
                      <span className={`inline-flex items-center gap-1.75 text-[12.5px] font-semibold ${st.colorClassName}`}>
                        <span className={`h-1.5 w-1.5 rounded-full flex-none ${st.dotClassName}`} />
                        {st.label}
                      </span>
                    </div>
                    <div className="flex-none">
                      <span className={`inline-flex items-center h-5.5 px-2.25 rounded-full text-[11.5px] font-semibold ${prio.fgClassName} ${prio.bgClassName}`}>{prio.label}</span>
                    </div>
                    <div className="flex-none flex justify-end gap-1.5 ml-auto">
                      <button type="button"
                        onClick={() => setProfileLead(lead)}
                        className="inline-flex items-center gap-1.5 h-7.5 px-2.75 rounded-md border border-[#D6E0F3] bg-[#EEF3FC] text-primary font-sans text-[12px] font-semibold cursor-pointer hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                        Profile
                      </button>
                      <button type="button"
                        title={isOpen ? "Hide documents" : "See documents"}
                        aria-label={isOpen ? "Hide documents" : `See ${lead.document_count} documents`}
                        onClick={() => setExpandedDocumentsFor(isOpen ? null : lead.submission_id)}
                        className="inline-flex items-center gap-1.25 h-7.5 px-2.5 rounded-md border border-line bg-white text-ink-nav font-sans text-[12px] font-semibold cursor-pointer hover:bg-[#F1F3F8] hover:text-[#101B33]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v5h5"></path></svg>
                        {lead.document_count}
                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className={`[transition:transform_.12s_ease] ${isOpen ? "transform-[rotate(180deg)]" : "transform-none"}`}><path d="m6 9 6 6 6-6"></path></svg>
                      </button>
                      {canDelete && (
                        <button type="button"
                          title="Delete lead"
                          aria-label={`Delete ${lead.name}'s lead`}
                          disabled={deletingId === lead.submission_id}
                          onClick={() => handleDelete(lead)}
                          className="inline-flex items-center justify-center h-7.5 w-7.5 rounded-md border border-status-red-line bg-white text-status-red cursor-pointer hover:bg-[rgba(225,29,72,.06)] disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <IconTrash className="h-3.5 w-3.5" />
                        </button>
                      )}
                    </div>
                  </div>
                  {isOpen && (
                    <div className="pt-0 pr-5 pb-4.5 pl-15.75 animate-[fin_0.16s_ease-out]">
                      <DocumentsPanel submissionId={lead.submission_id} />
                    </div>
                  )}
                </li>
              );
            })}
            </ul>
          )}

          {/* Pagination */}
          {sorted.length > 0 && (
            <div
              className={`fixed right-0 bottom-0 z-15 flex flex-wrap items-center gap-3 py-3 px-[clamp(16px,3vw,32px)] bg-white/92 backdrop-blur-[10px] border-t border-line ${sidebarOffsetClass}`}
            >
              <span className="text-[12.5px] text-ink-faint">
                Showing {Math.min((currentPage - 1) * PER_PAGE + 1, sorted.length)}–{Math.min(currentPage * PER_PAGE, sorted.length)} of {sorted.length} leads
              </span>
              <div className="ml-auto flex flex-wrap items-center justify-end gap-1.5">
                <button type="button" title="Previous" aria-label="Previous page" disabled={currentPage <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage > 1 ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
                </button>
                {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
                  <button key={n} type="button" onClick={() => setPage(n)}
                    className={`min-w-7.5 h-7.5 px-2.25 rounded-md border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
                      n === currentPage ? "border-navy-deep bg-navy-deep text-white" : "border-line bg-white text-ink-nav"
                    }`}
                  >{n}</button>
                ))}
                <button type="button" title="Next" aria-label="Next page" disabled={currentPage >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage < totalPages ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m9 18 6-6-6-6"></path></svg>
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {profileLead && (
        <StudentProfileModal record={profileLead} onClose={() => setProfileLead(null)} />
      )}
    </div>
  );
}
