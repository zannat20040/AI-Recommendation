"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type RecordListItem, type RecordListPage } from "@/lib/api";
import { StudentProfileModal } from "@/components/StudentProfileModal";
import { RecordRow } from "@/components/records/RecordRow";
import { PaginationBar } from "@/components/records/PaginationBar";
import { SkeletonListRow } from "@/components/skeletons/Skeleton";

type TabKey = "all" | "unreviewed" | "approved" | "flagged";

// Rows per page -- also the page_size sent to the server (it returns only this many).
// Matches PaginationBar's own PER_PAGE, which computes the "Showing x-y" text.
const PER_PAGE = 10;

// Same priority rule the backend applies (per-candidate approve/flag,
// 2026-08-16): ANY flagged candidate -> the whole row reads "Flagged";
// else, only when every real candidate is approved -> "Approved";
// otherwise "Unreviewed". Mirrored here so an optimistic update after one
// candidate's Approve/Flag doesn't have to wait on a full re-fetch to show
// the row's own aggregate status changing.
function derivePriorityStatus(candidates: { review_status: string | null }[]): string | null {
  if (candidates.some((c) => c.review_status === "flagged")) return "flagged";
  if (candidates.length > 0 && candidates.every((c) => c.review_status === "approved")) return "approved";
  return null;
}

function statusLabel(status: string | null): string {
  if (status === "approved") return "Approved";
  if (status === "flagged") return "Flagged";
  return "Unreviewed";
}

export default function RecordsPage() {
  // One server page (rows + tab counts); null until the first load.
  const [pageData, setPageData] = useState<RecordListPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [profileRecord, setProfileRecord] = useState<RecordListItem | null>(null);
  const [tab, setTab] = useState<TabKey>("all");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [page, setPage] = useState(1);
  // Matches Sidebar.tsx's own real breakpoints/widths exactly (2026-10
  // fix, same as alumni/leads pages): below 640 the sidebar is a toggled
  // overlay with ZERO permanent layout width, not just narrow-vs-full.
  const [sidebarOffsetClass, setSidebarOffsetClass] = useState("left-62.5");
  const [pendingId, setPendingId] = useState<string | null>(null);

  useEffect(() => {
    function sync() {
      const width = window.innerWidth;
      setSidebarOffsetClass(width < 640 ? "left-0" : width < 940 ? "left-17.5" : "left-62.5");
    }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  // Wait for the typing to pause before asking the server to search.
  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedSearch(search.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(t);
  }, [search]);

  // The tab filter, search, counts and paging all happen on the server: every
  // change below refetches just the current page. `cancelled` drops a slow
  // earlier response that would otherwise overwrite a newer one.
  useEffect(() => {
    let cancelled = false;
    setError(null);
    setLoading(true);
    api
      .listRecordsPage({ page, pageSize: PER_PAGE, tab, search: debouncedSearch })
      .then((data) => {
        if (cancelled) return;
        setPageData(data);
        // the server clamps a page past the end to the last real page
        if (data.page !== page) setPage(data.page);
      })
      .catch((exc) => {
        if (!cancelled) setError(exc instanceof ApiError ? exc.message : String(exc));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [page, tab, debouncedSearch, reloadKey]);

  const load = useCallback(() => setReloadKey((k) => k + 1), []);

  const handleReviewed = useCallback(
    (
      aiResponseId: number,
      masterUniversityId: string,
      reviewStatus: string,
      reviewStatusLabel: string,
    ) => {
      setPageData((prev) =>
        prev
          ? { ...prev, items: prev.items.map((r) => {
              if (r.ai_response_id !== aiResponseId) return r;
              const ranked_candidates = r.ranked_candidates.map((c) =>
                c.master_university_id === masterUniversityId
                  ? { ...c, review_status: reviewStatus, review_status_label: reviewStatusLabel }
                  : c,
              );
              const derived = derivePriorityStatus(ranked_candidates);
              return {
                ...r,
                ranked_candidates,
                review_status: derived,
                review_status_label: statusLabel(derived),
              };
            }) }
          : prev,
      );
      // The tab counts and which rows belong to this tab live on the server:
      // refetch so they reflect the review that was just saved.
      load();
    },
    [load],
  );

  const records = pageData?.items;
  const total = pageData?.total ?? 0;
  const totalPages = pageData?.total_pages ?? 1;
  const currentPage = pageData?.page ?? page;

  // Tab COUNTS are per-recommendation (candidate), not per-row -- "All
  // records" is the one exception, since it's counting rows, not options.
  // All four come from the server.
  const tabs: { key: TabKey; label: string; count: number }[] = [
    { key: "all", label: "All records", count: pageData?.tab_counts.all ?? 0 },
    { key: "unreviewed", label: "Unreviewed", count: pageData?.tab_counts.unreviewed ?? 0 },
    { key: "approved", label: "Approved", count: pageData?.tab_counts.approved ?? 0 },
    { key: "flagged", label: "Flagged", count: pageData?.tab_counts.flagged ?? 0 },
  ];

  return (
    <div className="w-full max-w-280 mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      {/* Header */}
      <div className="min-w-65">
        <h1 className="m-0 font-display text-[clamp(23px,3vw,28px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.15]">Student records</h1>
        <p className="mt-1.5 mb-0 text-[13.5px] text-ink-muted max-w-[62ch] text-pretty">
          Every recommendation the engine generated, kept here so it can be verified before it&apos;s trusted. Expand a record to read its reasoning, or open the profile it was based on.
        </p>
      </div>

      {/* Tabs + search */}
      <div className="flex flex-wrap items-center gap-4.5 border-b border-line">
        <div className="flex flex-wrap gap-4.5">
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => { setTab(t.key); setPage(1); }}
              className={`border-0 bg-transparent pb-2.75 font-sans text-[13px] cursor-pointer hover:text-[#101B33] ${
                tab === t.key ? "font-semibold text-ink-strong shadow-[inset_0_-2px_0_#17356E]" : "font-medium text-ink-faint shadow-none"
              }`}
            >
              {t.label} <span className="text-[#A7AEBC] font-medium">{t.count}</span>
            </button>
          ))}
        </div>
        <div className="ml-auto pb-1.75 relative min-w-50">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" className="absolute left-0 top-2"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
          <input
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder="Search students"
            className="w-full h-6.5 border-0 bg-transparent pl-5.5 font-sans text-[13px] text-ink outline-none"
          />
        </div>
      </div>

      {error && (
        <div className="py-3.5 px-4 rounded-xl border border-status-red/30 bg-status-red/10 text-status-red-tint text-[13px]">{error}</div>
      )}

      {!pageData && !error && (
        <div className="bg-white border border-line rounded-xl">
          <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
            <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Student</span>
            <span className="w-37.5 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Generated</span>
            <span className="w-29 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Options</span>
            <span className="w-28 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
            <span className="w-33 flex-none" />
          </div>
          <ul>
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonListRow key={i} showAvatar={false} actionCount={1} />
            ))}
          </ul>
        </div>
      )}

      {records && (
        <div className={`bg-white border border-line rounded-xl transition-opacity ${loading ? "opacity-60" : ""}`}>
          {/* Table header */}
          <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
            <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Student</span>
            <span className="w-37.5 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Generated</span>
            <span className="w-29 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Options</span>
            <span className="w-28 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
            <span className="w-33 flex-none" />
          </div>

          {total === 0 ? (
            <div className="py-12 px-5 text-center">
              <div className="font-display text-[15px] font-semibold text-ink-strong">No records match this filter</div>
              <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
            </div>
          ) : (
            <ul>
              {records.map((record) => (
                <RecordRow
                  key={record.ai_response_id}
                  record={record}
                  isOpen={expandedId === record.ai_response_id}
                  onToggle={() => setExpandedId(expandedId === record.ai_response_id ? null : record.ai_response_id)}
                  onOpenProfile={() => setProfileRecord(record)}
                  pendingId={pendingId}
                  setPendingId={setPendingId}
                  onReviewed={handleReviewed}
                />
              ))}
            </ul>
          )}

          {/* Pagination */}
          {total > 0 && (
            <PaginationBar
              currentPage={currentPage}
              totalPages={totalPages}
              filteredLength={total}
              sidebarOffsetClass={sidebarOffsetClass}
              onPageChange={setPage}
            />
          )}
        </div>
      )}

      {profileRecord && (
        <StudentProfileModal record={profileRecord} onClose={() => setProfileRecord(null)} />
      )}
    </div>
  );
}
