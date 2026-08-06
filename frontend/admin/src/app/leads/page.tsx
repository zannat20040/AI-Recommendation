"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type LeadListItem } from "@/lib/api";
import { DocumentsPanel } from "@/components/DocumentsPanel";
import { StudentProfileModal } from "@/components/StudentProfileModal";

type TabKey = "all" | "unreviewed" | "approved" | "flagged";

const PER_PAGE = 10;

const AVATAR_PAIRS = [
  ["#DDE5F4", "#17356E"], ["#E4E0F7", "#5B3FBF"], ["#DCEFE6", "#0F7A5A"], ["#F6E4DC", "#A2542C"],
] as const;

function statusInfo(lead: LeadListItem) {
  if (lead.review_status === "approved") return { label: lead.review_status_label, dot: "#10B981", color: "#0F7A5A" };
  if (lead.review_status === "flagged") return { label: lead.review_status_label, dot: "#E11D48", color: "#C51739" };
  return { label: "Unreviewed", dot: "#94A0B4", color: "#5E6A7D" };
}

function priorityInfo(priority: string | null) {
  if (priority === "high") return { label: "High", fg: "#B4791A", bg: "rgba(217,145,32,.12)" };
  if (priority === "medium") return { label: "Medium", fg: "#4A5567", bg: "#F1F3F8" };
  return { label: "Low", fg: "#7D8799", bg: "#F6F7FB" };
}

export default function LeadsPage() {
  const [leads, setLeads] = useState<LeadListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedDocumentsFor, setExpandedDocumentsFor] = useState<string | null>(null);
  const [profileLead, setProfileLead] = useState<LeadListItem | null>(null);
  const [tab, setTab] = useState<TabKey>("all");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [narrow, setNarrow] = useState(false);

  useEffect(() => {
    function sync() { setNarrow(window.innerWidth < 940); }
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

  const stats = {
    total: leads?.length ?? 0,
    unreviewed: leads?.filter((l) => l.review_status === null).length ?? 0,
    highPriority: leads?.filter((l) => l.priority === "high").length ?? 0,
    docsOnFile: leads?.length ?? 0,
  };

  const statCards = [
    { label: "Total leads", value: stats.total, note: "all time", fg: "#0C1730" },
    { label: "Awaiting review", value: stats.unreviewed, note: "needs a counsellor", fg: "#B4791A" },
    { label: "High priority", value: stats.highPriority, note: "follow up today", fg: "#C51739" },
    { label: "Leads on file", value: stats.docsOnFile, note: "across all leads", fg: "#0C1730" },
  ];

  const tabs: { key: TabKey; label: string; count: number }[] = [
    { key: "all", label: "All leads", count: stats.total },
    { key: "unreviewed", label: "Unreviewed", count: stats.unreviewed },
    { key: "approved", label: "Approved", count: leads?.filter((l) => l.review_status === "approved").length ?? 0 },
    { key: "flagged", label: "Contacted", count: leads?.filter((l) => l.review_status === "flagged").length ?? 0 },
  ];

  const filtered = (leads ?? []).filter((l) => {
    if (tab !== "all") {
      if (tab === "unreviewed" && l.review_status !== null) return false;
      if (tab !== "unreviewed" && l.review_status !== tab) return false;
    }
    if (!search.trim()) return true;
    const q = search.toLowerCase();
    return (l.name + " " + l.email + " " + l.phone).toLowerCase().includes(q);
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / PER_PAGE));
  const currentPage = Math.min(page, totalPages);
  const paginated = filtered.slice((currentPage - 1) * PER_PAGE, currentPage * PER_PAGE);

  return (
    <div
      style={{
        width: "100%", maxWidth: "1120px", margin: "0 auto",
        padding: "clamp(22px, 3vw, 36px) clamp(16px, 3vw, 32px) 96px",
        display: "flex", flexDirection: "column", gap: "22px",
      }}
    >
      {/* Header + Export */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "flex-start", gap: "16px" }}>
        <div style={{ flex: "1 1 340px", minWidth: "260px" }}>
          <h1 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "clamp(23px, 3vw, 28px)", fontWeight: 700, letterSpacing: "-0.035em", color: "#0C1730", lineHeight: 1.15 }}>Leads</h1>
          <p style={{ margin: "6px 0 0", fontSize: "13.5px", color: "#6B7688", maxWidth: "62ch", textWrap: "pretty" }}>
            Every student who has reached out, one row each, with their latest recommendation, the documents they uploaded, and how urgently they need a counsellor.
          </p>
        </div>
        <button
          type="button"
          style={{ flex: "0 0 auto", display: "inline-flex", alignItems: "center", gap: "8px", height: "36px", padding: "0 14px", borderRadius: "7px", border: "1px solid #D6E0F3", background: "#EEF3FC", color: "#17356E", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, whiteSpace: "nowrap", cursor: "pointer" }}
          className="hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path></svg>
          Export CSV
        </button>
      </div>

      {/* Stats row */}
      {leads && leads.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
          {statCards.map((s) => (
            <div key={s.label} style={{ flex: "1 1 170px", background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", padding: "13px 15px" }}>
              <div style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>{s.label}</div>
              <div style={{ marginTop: "5px", display: "flex", alignItems: "baseline", gap: "8px" }}>
                <span style={{ fontFamily: "var(--font-display)", fontSize: "22px", fontWeight: 700, letterSpacing: "-0.03em", color: s.fg }}>{s.value}</span>
                <span style={{ fontSize: "11.5px", color: "#8A93A3" }}>{s.note}</span>
              </div>
            </div>
          ))}
        </div>
      )}

      {error && (
        <div style={{ padding: "14px 16px", borderRadius: "12px", border: "1px solid rgba(225,29,72,.30)", background: "rgba(225,29,72,.10)", color: "#9F1239", fontSize: "13px" }}>{error}</div>
      )}

      {!leads && !error && (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", padding: "48px 20px", textAlign: "center" }}>
          <span style={{ display: "inline-block", width: "32px", height: "32px", border: "3px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
        </div>
      )}

      {leads && leads.length === 0 && (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", padding: "48px 20px", textAlign: "center" }}>
          <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>No leads yet</div>
        </div>
      )}

      {/* Tabs + search */}
      {leads && leads.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "18px", borderBottom: "1px solid #E4E7EF" }}>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "18px" }}>
            {tabs.map((t) => (
              <button key={t.key} type="button"
                onClick={() => { setTab(t.key); setPage(1); }}
                style={{ border: 0, background: "transparent", padding: "0 0 11px", fontFamily: "var(--font-sans)", fontSize: "13px", fontWeight: tab === t.key ? 600 : 500, color: tab === t.key ? "#0C1730" : "#7D8799", cursor: "pointer", boxShadow: tab === t.key ? "inset 0 -2px 0 #17356E" : "none" }}
                className="hover:text-[#101B33]"
              >
                {t.label} <span style={{ color: "#A7AEBC", fontWeight: 500 }}>{t.count}</span>
              </button>
            ))}
          </div>
          <div style={{ marginLeft: "auto", paddingBottom: "7px", position: "relative", minWidth: "140px", flex: "0 1 200px" }}>
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" style={{ position: "absolute", left: 0, top: "8px" }}><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
            <input value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} placeholder="Search name, email or phone" style={{ width: "100%", height: "26px", border: 0, background: "transparent", padding: "0 0 0 22px", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", outline: "none" }} />
          </div>
        </div>
      )}

      {/* Leads table */}
      {leads && leads.length > 0 && (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", overflow: "hidden" }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "16px", padding: "10px 20px", borderBottom: "1px solid #EEF0F5", background: "#FBFCFE", borderRadius: "12px 12px 0 0" }}>
            <span style={{ flex: "1 1 260px", minWidth: "120px", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Student</span>
            <span style={{ flex: "0 1 230px", minWidth: "0", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Latest suggestion</span>
            <span style={{ flex: "0 1 auto", minWidth: "80px", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Status</span>
            <span style={{ flex: "0 1 auto", minWidth: "60px", fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Priority</span>
            <span style={{ flex: "0 0 auto", marginLeft: "auto" }} />
          </div>

          {filtered.length === 0 ? (
            <div style={{ padding: "48px 20px", textAlign: "center" }}>
              <div style={{ fontFamily: "var(--font-display)", fontSize: "15px", fontWeight: 600, color: "#0C1730" }}>No leads match this filter</div>
              <div style={{ marginTop: "5px", fontSize: "12.5px", color: "#7D8799" }}>Try another tab or clear the search.</div>
            </div>
          ) : (
            paginated.map((lead, i) => {
              const isOpen = expandedDocumentsFor === lead.submission_id;
              const st = statusInfo(lead);
              const prio = priorityInfo(lead.priority);
              const pair = AVATAR_PAIRS[(i + (currentPage - 1) * PER_PAGE) % AVATAR_PAIRS.length];
              const initials = lead.name.split(" ").filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
              const suggestionText = lead.suggested_universities.length > 0 ? lead.suggested_universities.join(", ") : "No suggestion yet";

              return (
                <div key={lead.submission_id} style={{ borderBottom: "1px solid #F2F4F8" }}>
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "12px", padding: "14px 20px" }} className="hover:bg-[#FBFCFE]">
                    <div style={{ flex: "1 1 260px", minWidth: "120px", display: "flex", alignItems: "center", gap: "11px" }}>
                      <div style={{ width: "32px", height: "32px", flex: "0 0 auto", borderRadius: "999px", background: pair[0], color: pair[1], display: "grid", placeItems: "center", fontSize: "11.5px", fontWeight: 700 }}>{initials}</div>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontSize: "14px", fontWeight: 600, color: "#0C1730", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{lead.name}</div>
                        <div style={{ marginTop: "2px", fontSize: "12px", color: "#7D8799", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{lead.email} · {lead.phone}</div>
                      </div>
                    </div>
                    <div style={{ flex: "0 1 230px", minWidth: "120px", fontSize: "12.5px", lineHeight: 1.45, color: lead.suggested_universities.length > 0 ? "#4A5567" : "#A7AEBC", fontStyle: lead.suggested_universities.length > 0 ? "normal" : "italic", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {suggestionText}
                    </div>
                    <div style={{ flex: "0 0 auto" }}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: "7px", fontSize: "12.5px", fontWeight: 600, color: st.color }}>
                        <span style={{ width: "6px", height: "6px", borderRadius: "999px", flex: "0 0 auto", background: st.dot }} />
                        {st.label}
                      </span>
                    </div>
                    <div style={{ flex: "0 0 auto" }}>
                      <span style={{ display: "inline-flex", alignItems: "center", height: "22px", padding: "0 9px", borderRadius: "999px", fontSize: "11.5px", fontWeight: 600, color: prio.fg, background: prio.bg }}>{prio.label}</span>
                    </div>
                    <div style={{ flex: "0 0 auto", display: "flex", justifyContent: "flex-end", gap: "6px", marginLeft: "auto" }}>
                      <button type="button"
                        onClick={() => setProfileLead(lead)}
                        style={{ display: "inline-flex", alignItems: "center", gap: "6px", height: "30px", padding: "0 11px", borderRadius: "6px", border: "1px solid #D6E0F3", background: "#EEF3FC", color: "#17356E", fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, cursor: "pointer" }}
                        className="hover:bg-[#E2EAFA] hover:border-[#BFD0EC]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                        Profile
                      </button>
                      <button type="button"
                        title={isOpen ? "Hide documents" : "See documents"}
                        onClick={() => setExpandedDocumentsFor(isOpen ? null : lead.submission_id)}
                        style={{ display: "inline-flex", alignItems: "center", gap: "5px", height: "30px", padding: "0 10px", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: "#4A5567", fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, cursor: "pointer" }}
                        className="hover:bg-[#F1F3F8] hover:text-[#101B33]"
                      >
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v5h5"></path></svg>
                        {lead.document_count}
                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#A7AEBC" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ transform: isOpen ? "rotate(180deg)" : "none", transition: "transform .12s ease" }}><path d="m6 9 6 6 6-6"></path></svg>
                      </button>
                    </div>
                  </div>
                  {isOpen && (
                    <div style={{ padding: "0 20px 18px 63px", animation: "fin .16s ease-out" }}>
                      <DocumentsPanel submissionId={lead.submission_id} />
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
                Showing {Math.min((currentPage - 1) * PER_PAGE + 1, filtered.length)}–{Math.min(currentPage * PER_PAGE, filtered.length)} of {filtered.length} leads
              </span>
              <div style={{ marginLeft: "auto", display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "flex-end", gap: "6px" }}>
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

      {profileLead && (
        <StudentProfileModal record={profileLead} onClose={() => setProfileLead(null)} />
      )}
    </div>
  );
}
