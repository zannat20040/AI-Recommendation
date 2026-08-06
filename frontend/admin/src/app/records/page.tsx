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

  function statusInfo(r: RecordListItem) {
    if (r.review_status === "approved") return { label: r.review_status_label, dot: "#10B981", color: "#0F7A5A" };
    if (r.review_status === "flagged") return { label: r.review_status_label, dot: "#E11D48", color: "#C51739" };
    return { label: "Unreviewed", dot: "#94A0B4", color: "#5E6A7D" };
  }

  return (
    <div
      style={{
        width: "100%",
        maxWidth: "1120px",
        margin: "0 auto",
        padding: "clamp(22px, 3vw, 36px) clamp(16px, 3vw, 32px) 96px",
        display: "flex",
        flexDirection: "column",
        gap: "22px",
      }}
    >
      {/* Header */}
      <div style={{ minWidth: "260px" }}>
        <h1 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "clamp(23px, 3vw, 28px)", fontWeight: 700, letterSpacing: "-0.035em", color: "#0C1730", lineHeight: 1.15 }}>Student records</h1>
        <p style={{ margin: "6px 0 0", fontSize: "13.5px", color: "#6B7688", maxWidth: "62ch", textWrap: "pretty" }}>
          Every recommendation the engine generated, kept here so it can be verified before it&apos;s trusted. Expand a record to read its reasoning, or open the profile it was based on.
        </p>
      </div>

      {/* Tabs + search */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "18px", borderBottom: "1px solid #E4E7EF" }}>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "18px" }}>
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => { setTab(t.key); setPage(1); }}
              style={{
                border: 0, background: "transparent", padding: "0 0 11px",
                fontFamily: "var(--font-sans)", fontSize: "13px",
                fontWeight: tab === t.key ? 600 : 500,
                color: tab === t.key ? "#0C1730" : "#7D8799",
                cursor: "pointer",
                boxShadow: tab === t.key ? "inset 0 -2px 0 #17356E" : "none",
              }}
              className="hover:text-[#101B33]"
            >
              {t.label} <span style={{ color: "#A7AEBC", fontWeight: 500 }}>{t.count}</span>
            </button>
          ))}
        </div>
        <div style={{ marginLeft: "auto", paddingBottom: "7px", position: "relative", minWidth: "200px" }}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" style={{ position: "absolute", left: 0, top: "8px" }}><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
          <input
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder="Search students"
            style={{ width: "100%", height: "26px", border: 0, background: "transparent", padding: "0 0 0 22px", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", outline: "none" }}
          />
        </div>
      </div>

      {error && (
        <div style={{ padding: "14px 16px", borderRadius: "12px", border: "1px solid rgba(225,29,72,.30)", background: "rgba(225,29,72,.10)", color: "#9F1239", fontSize: "13px" }}>{error}</div>
      )}

      {!records && !error && (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", padding: "48px 20px", textAlign: "center" }}>
          <span style={{ display: "inline-block", width: "32px", height: "32px", border: "3px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
        </div>
      )}

      {records && (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px" }}>
          {/* Table header */}
          <div style={{ display: "flex", alignItems: "center", gap: "16px", padding: "10px 20px", borderBottom: "1px solid #EEF0F5", background: "#FBFCFE", borderRadius: "12px 12px 0 0" }}>
            <span style={{ flex: "1 1 0", minWidth: 0, fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Student</span>
            <span style={{ width: "150px", flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Generated</span>
            <span style={{ width: "116px", flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Options</span>
            <span style={{ width: "112px", flex: "0 0 auto", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Status</span>
            <span style={{ width: "132px", flex: "0 0 auto" }} />
          </div>

          {filtered.length === 0 ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>No records match this filter</div>
              <div style={{ marginTop: "5px", fontSize: "12.5px", color: "#7D8799" }}>Try another tab or clear the search.</div>
            </div>
          ) : (
            paginated.map((record) => {
              const isOpen = expandedId === record.ai_response_id;
              const st = statusInfo(record);

              return (
                <div key={record.ai_response_id} style={{ borderBottom: "1px solid #F2F4F8" }}>
                  {/* Collapsed row */}
                  <div
                    onClick={() => setExpandedId(isOpen ? null : record.ai_response_id)}
                    style={{ display: "flex", alignItems: "center", gap: "16px", padding: "14px 20px", cursor: "pointer" }}
                    className="hover:bg-[#FBFCFE]"
                  >
                    <div style={{ flex: "1 1 0", minWidth: 0, display: "flex", alignItems: "center", gap: "11px" }}>
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" style={{ flex: "0 0 auto", transform: isOpen ? "rotate(90deg)" : "none", transition: "transform .12s ease" }}><path d="m9 18 6-6-6-6"></path></svg>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: "14px", fontWeight: 600, color: "#0C1730", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{record.name}</div>
                        <div style={{ marginTop: "3px", fontSize: "12.5px", color: "#7D8799", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{record.path_label}</div>
                      </div>
                    </div>
                    <div style={{ width: "150px", flex: "0 0 auto", fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#7D8799" }}>
                      {new Date(record.created_at).toLocaleString()}
                    </div>
                    <div style={{ width: "116px", flex: "0 0 auto", fontSize: "12.5px", color: "#4A5567" }}>
                      {record.ranked_candidates.length === 1 ? "1 option" : `${record.ranked_candidates.length} options`}
                    </div>
                    <div style={{ width: "112px", flex: "0 0 auto" }}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: "7px", fontSize: "12.5px", fontWeight: 600, color: st.color }}>
                        <span style={{ width: "6px", height: "6px", borderRadius: "999px", flex: "0 0 auto", background: st.dot }} />
                        {st.label}
                      </span>
                    </div>
                    <div style={{ width: "132px", flex: "0 0 auto", display: "flex", justifyContent: "flex-end", gap: "6px" }}>
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); setProfileRecord(record); }}
                        style={{
                          display: "inline-flex", alignItems: "center", gap: "6px", height: "30px", padding: "0 11px",
                          borderRadius: "6px", border: "1px solid #D6E0F3", background: "#EEF3FC", color: "#17356E",
                          fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, cursor: "pointer",
                        }}
                        className="hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                        Profile
                      </button>
                    </div>
                  </div>

                  {/* Expanded panel */}
                  {isOpen && (
                    <div style={{ padding: "2px 20px 20px", animation: "fin .16s ease-out" }}>
                      <div style={{ border: "1px solid #E9EDF5", borderRadius: "10px", background: "#FBFCFE", padding: "16px 18px", display: "flex", flexDirection: "column", gap: "14px" }}>
                        {record.opening_message && (
                          <p style={{ margin: 0, fontSize: "13px", lineHeight: 1.65, color: "#3F4A5C", textWrap: "pretty" }}>{record.opening_message}</p>
                        )}

                        {record.data_quality_note && (
                          <div style={{ borderRadius: "10px", border: "1px solid rgba(245,158,11,.30)", background: "rgba(245,158,11,.10)", padding: "14px" }}>
                            <div style={{ fontSize: "11px", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "#96620A", marginBottom: "4px" }}>Data quality note</div>
                            <p style={{ margin: 0, fontSize: "13px", color: "#101B33" }}>{record.data_quality_note}</p>
                          </div>
                        )}

                        {record.ranked_candidates.length > 0 && (
                          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
                            {record.ranked_candidates.map((c, i) => (
                              <div key={i} style={{ background: "#fff", border: "1px solid #E9EDF5", borderRadius: "9px", padding: "13px 15px" }}>
                                <div style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "10px" }}>
                                  <span style={{ fontFamily: "var(--font-display)", fontSize: "13.5px", fontWeight: 600, letterSpacing: "-0.02em", color: "#0C1730" }}>{c.rank}. {c.university_name}</span>
                                  <span style={{ marginLeft: "auto", fontSize: "11px", fontWeight: 600, color: c.meets_threshold ? "#0F766E" : "#96620A" }}>{c.confidence_label}</span>
                                </div>
                                <div style={{ marginTop: "3px", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.08em", textTransform: "uppercase", color: "#A7AEBC" }}>{c.source_label}</div>
                                {c.justification && <p style={{ margin: "9px 0 0", fontSize: "12.5px", lineHeight: 1.6, color: "#5A6577", textWrap: "pretty" }}>{c.justification}</p>}
                              </div>
                            ))}
                          </div>
                        )}

                        {record.closing_advice && (
                          <p style={{ margin: 0, fontSize: "13px", lineHeight: 1.65, color: "#3F4A5C", textWrap: "pretty" }}>{record.closing_advice}</p>
                        )}

                        {record.improvement_advice && (
                          <div style={{ borderRadius: "10px", border: "1px solid rgba(23,53,110,.30)", background: "rgba(23,53,110,.05)", padding: "14px" }}>
                            <div style={{ fontSize: "11px", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em", color: "#17356E", marginBottom: "4px" }}>Advisor note</div>
                            <p style={{ margin: 0, fontSize: "13px", color: "#6B7688" }}>{record.improvement_advice}</p>
                          </div>
                        )}

                        <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", paddingTop: "2px" }}>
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
                                  style={{ display: "inline-flex", alignItems: "center", gap: "7px", height: "34px", padding: "0 14px", borderRadius: "7px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1 }}
                                  className="hover:bg-[#17356E]"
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
                                  style={{ display: "inline-flex", alignItems: "center", gap: "7px", height: "34px", padding: "0 13px", borderRadius: "7px", border: "1px solid #F5D3DA", background: "#FEF3F5", color: "#D6224A", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: disabled ? "not-allowed" : "pointer", opacity: disabled ? 0.5 : 1 }}
                                  className="hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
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
              style={{
                position: "fixed", left: narrow ? "70px" : "250px", right: 0, bottom: 0, zIndex: 15,
                display: "flex", flexWrap: "wrap", alignItems: "center", gap: "12px",
                padding: "12px clamp(16px, 3vw, 32px)", background: "rgba(255,255,255,0.92)",
                backdropFilter: "blur(10px)", borderTop: "1px solid #E4E7EF",
              }}
            >
              <span style={{ fontSize: "12.5px", color: "#7D8799" }}>
                Showing {Math.min((currentPage - 1) * PER_PAGE + 1, filtered.length)}–{Math.min(currentPage * PER_PAGE, filtered.length)} of {filtered.length} records
              </span>
              <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: "6px" }}>
                <button type="button" title="Previous" disabled={currentPage <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: currentPage > 1 ? "#4A5567" : "#C7CDD9", cursor: currentPage > 1 ? "pointer" : "not-allowed" }}
                  className="hover:bg-[#F1F3F8]"
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
                </button>
                {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
                  <button key={n} type="button" onClick={() => setPage(n)}
                    style={{ minWidth: "30px", height: "30px", padding: "0 9px", borderRadius: "6px", border: `1px solid ${n === currentPage ? "#0F2450" : "#E4E7EF"}`, background: n === currentPage ? "#0F2450" : "#fff", color: n === currentPage ? "#fff" : "#4A5567", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer" }}
                    className="hover:brightness-[.97]"
                  >{n}</button>
                ))}
                <button type="button" title="Next" disabled={currentPage >= totalPages}
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: currentPage < totalPages ? "#4A5567" : "#C7CDD9", cursor: currentPage < totalPages ? "pointer" : "not-allowed" }}
                  className="hover:bg-[#F1F3F8]"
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
