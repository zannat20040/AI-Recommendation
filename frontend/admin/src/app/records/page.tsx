"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type RecordListItem } from "@/lib/api";
import { StudentProfileModal } from "@/components/StudentProfileModal";

type TabKey = "all" | "unreviewed" | "approved" | "flagged";

const PER_PAGE = 10;

export default function RecordsPage() {
  const [records, setRecords] = useState<RecordListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [profileRecord, setProfileRecord] = useState<RecordListItem | null>(null);
  const [tab, setTab] = useState<TabKey>("all");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [narrow, setNarrow] = useState(false);
  const [pendingId, setPendingId] = useState<number | null>(null);

  useEffect(() => {
    function sync() { setNarrow(window.innerWidth < 940); }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  const load = useCallback(() => {
    setError(null);
    api
      .listRecords()
      .then(setRecords)
      .catch((exc) => setError(exc instanceof ApiError ? exc.message : String(exc)));
  }, []);

  useEffect(() => { load(); }, [load]);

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

  const tabs: { key: TabKey; label: string; count: number }[] = [
    { key: "all", label: "All records", count: stats.total },
    { key: "unreviewed", label: "Unreviewed", count: stats.unreviewed },
    { key: "approved", label: "Approved", count: stats.approved },
    { key: "flagged", label: "Flagged", count: stats.flagged },
  ];

  const filtered = (records ?? []).filter((r) => {
    if (tab !== "all") {
      if (tab === "unreviewed" && r.review_status !== null) return false;
      if (tab !== "unreviewed" && r.review_status !== tab) return false;
    }
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    return (r.name.toLowerCase().includes(q) || r.review_status_label.toLowerCase().includes(q));
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = filtered.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);

  // Literal per-status classes (not a template expression) for the same
  // static-scanning reason as similar dynamic-status helpers on /alumni and
  // /universities/[id]. #C51739 (flagged text), #94A0B4/#5E6A7D
  // (unreviewed dot/text) have no matching design token.
  function statusInfo(r: RecordListItem) {
    if (r.review_status === "approved") return { label: r.review_status_label, dotClassName: "bg-status-green-dot", colorClassName: "text-status-green" };
    if (r.review_status === "flagged") return { label: r.review_status_label, dotClassName: "bg-status-red", colorClassName: "text-[#C51739]" };
    return { label: "Unreviewed", dotClassName: "bg-[#94A0B4]", colorClassName: "text-[#5E6A7D]" };
  }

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

      {!records && !error && (
        <div className="bg-white border border-line rounded-xl py-12 px-5 text-center">
          <span className="inline-block h-8 w-8 border-[3px] border-line border-t-primary rounded-full animate-[spin_0.8s_linear_infinite]" />
        </div>
      )}

      {records && (
        <div className="bg-white border border-line rounded-xl">
          {/* Table header */}
          <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle rounded-t-xl">
            <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Student</span>
            <span className="w-37.5 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Generated</span>
            <span className="w-29 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Options</span>
            <span className="w-28 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
            <span className="w-33 flex-none" />
          </div>

          {filtered.length === 0 ? (
            <div className="py-12 px-5 text-center">
              <div className="font-display text-[15px] font-semibold text-ink-strong">No records match this filter</div>
              <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
            </div>
          ) : (
            paginated.map((record) => {
              const isOpen = expandedId === record.ai_response_id;
              const st = statusInfo(record);

              return (
                <div key={record.ai_response_id} className="border-b border-[#F2F4F8]">
                  {/* Collapsed row */}
                  <div
                    onClick={() => setExpandedId(isOpen ? null : record.ai_response_id)}
                    className="flex items-center gap-4 py-3.5 px-5 cursor-pointer hover:bg-surface-subtle"
                  >
                    <div className="flex-1 min-w-0 flex items-center gap-2.75">
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className={`flex-none transition-transform duration-[.12s] ease-[ease] ${isOpen ? "rotate-90" : "rotate-0"}`}><path d="m9 18 6-6-6-6"></path></svg>
                      <div className="min-w-0">
                        <div className="text-[14px] font-semibold text-ink-strong whitespace-nowrap overflow-hidden text-ellipsis">{record.name}</div>
                        <div className="mt-0.75 text-[12.5px] text-ink-faint whitespace-nowrap overflow-hidden text-ellipsis">{record.path_label}</div>
                      </div>
                    </div>
                    <div className="w-37.5 flex-none font-mono text-[11.5px] text-ink-faint">
                      {new Date(record.created_at).toLocaleString()}
                    </div>
                    <div className="w-29 flex-none text-[12.5px] text-ink-nav">
                      {record.ranked_candidates.length === 1 ? "1 option" : `${record.ranked_candidates.length} options`}
                    </div>
                    <div className="w-28 flex-none">
                      <span className={`inline-flex items-center gap-1.75 text-[12.5px] font-semibold ${st.colorClassName}`}>
                        <span className={`h-1.5 w-1.5 rounded-full flex-none ${st.dotClassName}`} />
                        {st.label}
                      </span>
                    </div>
                    <div className="w-33 flex-none flex justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); setProfileRecord(record); }}
                        className="inline-flex items-center gap-1.5 h-7.5 px-2.75 rounded-md border border-[#D6E0F3] bg-[#EEF3FC] text-primary font-sans text-[12px] font-semibold cursor-pointer hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                        Profile
                      </button>
                    </div>
                  </div>

                  {/* Expanded panel */}
                  {isOpen && (
                    <div className="pt-0.5 px-5 pb-5 animate-[fin_0.16s_ease-out]">
                      <div className="border border-[#E9EDF5] rounded-badge bg-surface-subtle py-4 px-4.5 flex flex-col gap-3.5">
                        {record.opening_message && (
                          <p className="m-0 text-[13px] leading-[1.65] text-[#3F4A5C] text-pretty">{record.opening_message}</p>
                        )}

                        {record.data_quality_note && (
                          <div className="rounded-badge border border-health-amber/30 bg-health-amber/10 p-3.5">
                            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-status-amber mb-1">Data quality note</div>
                            <p className="m-0 text-[13px] text-ink">{record.data_quality_note}</p>
                          </div>
                        )}

                        {record.ranked_candidates.length > 0 && (
                          <div className="flex flex-col gap-2.5">
                            {record.ranked_candidates.map((c, i) => (
                              <div key={i} className="bg-white border border-[#E9EDF5] rounded-[9px] py-3.25 px-3.75">
                                <div className="flex flex-wrap items-baseline gap-2.5">
                                  <span className="font-display text-[13.5px] font-semibold tracking-[-0.02em] text-ink-strong">{c.rank}. {c.university_name}</span>
                                  <span className={`ml-auto text-[11px] font-semibold ${c.meets_threshold ? "text-brand-tint" : "text-status-amber"}`}>{c.confidence_label}</span>
                                </div>
                                <div className="mt-0.75 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-[#A7AEBC]">{c.source_label}</div>
                                {c.justification && <p className="mt-2.25 mb-0 text-[12.5px] leading-[1.6] text-[#5A6577] text-pretty">{c.justification}</p>}
                              </div>
                            ))}
                          </div>
                        )}

                        {record.closing_advice && (
                          <p className="m-0 text-[13px] leading-[1.65] text-[#3F4A5C] text-pretty">{record.closing_advice}</p>
                        )}

                        {record.improvement_advice && (
                          <div className="rounded-badge border border-primary/30 bg-primary/5 p-3.5">
                            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-primary mb-1">Advisor note</div>
                            <p className="m-0 text-[13px] text-ink-muted">{record.improvement_advice}</p>
                          </div>
                        )}

                        <div className="flex flex-wrap gap-2 pt-0.5">
                          {(() => {
                            const isReviewed = record.review_status !== null;
                            const isPending = pendingId === record.ai_response_id;
                            const disabled = isReviewed || isPending;
                            return (
                              <>
                                <button
                                  type="button"
                                  disabled={disabled}
                                  onClick={async () => {
                                    setPendingId(record.ai_response_id);
                                    try {
                                      const result = await api.reviewAiResponse(record.ai_response_id, "approved");
                                      handleReviewed(record.ai_response_id, result.review_status ?? "approved", result.review_status_label);
                                      toast.success(`Recommendation for ${record.name} approved.`);
                                    } catch (exc) {
                                      toast.error(exc instanceof ApiError ? exc.message : String(exc));
                                    } finally {
                                      setPendingId(null);
                                    }
                                  }}
                                  className={`inline-flex items-center gap-1.75 h-8.5 px-3.5 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold hover:bg-[#17356E] ${disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer opacity-100"}`}
                                >
                                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
                                  Approve
                                </button>
                                <button
                                  type="button"
                                  disabled={disabled}
                                  onClick={async () => {
                                    setPendingId(record.ai_response_id);
                                    try {
                                      const result = await api.reviewAiResponse(record.ai_response_id, "flagged");
                                      handleReviewed(record.ai_response_id, result.review_status ?? "flagged", result.review_status_label);
                                      toast.success(`Recommendation for ${record.name} flagged.`);
                                    } catch (exc) {
                                      toast.error(exc instanceof ApiError ? exc.message : String(exc));
                                    } finally {
                                      setPendingId(null);
                                    }
                                  }}
                                  className={`inline-flex items-center gap-1.75 h-8.5 px-3.25 rounded-[7px] border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] font-sans text-[12.5px] font-semibold hover:bg-[#FBE3E8] hover:border-[#EFB9C4] ${disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer opacity-100"}`}
                                >
                                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1Z"></path><path d="M4 22v-7"></path></svg>
                                  Flag
                                </button>
                              </>
                            );
                          })()}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}

          {/* Pagination */}
          {filtered.length > 0 && (
            <div
              className={`fixed right-0 bottom-0 z-15 flex flex-wrap items-center gap-3 py-3 px-[clamp(16px,3vw,32px)] bg-white/92 backdrop-blur-[10px] border-t border-line ${narrow ? "left-17.5" : "left-62.5"}`}
            >
              <span className="text-[12.5px] text-ink-faint">
                Showing {Math.min((currentPage - 1) * PER_PAGE + 1, filtered.length)}–{Math.min(currentPage * PER_PAGE, filtered.length)} of {filtered.length} records
              </span>
              <div className="ml-auto flex items-center gap-1.5">
                <button type="button" title="Previous" disabled={currentPage <= 1}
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
                <button type="button" title="Next" disabled={currentPage >= totalPages}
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

      {profileRecord && (
        <StudentProfileModal record={profileRecord} onClose={() => setProfileRecord(null)} />
      )}
    </div>
  );
}
