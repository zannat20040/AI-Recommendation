import { toast } from "sonner";
import { ApiError, api, type RecordListItem } from "@/lib/api";

// Literal per-status classes (not a template expression) for the same
// static-scanning reason as similar dynamic-status helpers on /alumni and
// /universities/[id]. #C51739 (flagged text), #94A0B4/#5E6A7D
// (unreviewed dot/text) have no matching design token.
function statusInfo(r: RecordListItem) {
  if (r.review_status === "approved") return { label: r.review_status_label, dotClassName: "bg-status-green-dot", colorClassName: "text-status-green" };
  if (r.review_status === "flagged") return { label: r.review_status_label, dotClassName: "bg-status-red", colorClassName: "text-[#C51739]" };
  return { label: "Unreviewed", dotClassName: "bg-[#94A0B4]", colorClassName: "text-[#5E6A7D]" };
}

export function RecordRow({
  record,
  isOpen,
  onToggle,
  onOpenProfile,
  pendingId,
  setPendingId,
  onReviewed,
}: {
  record: RecordListItem;
  isOpen: boolean;
  onToggle: () => void;
  onOpenProfile: () => void;
  // Per-university approve/flag (2026-08-16): keyed by
  // `${ai_response_id}:${master_university_id}`, not just ai_response_id --
  // more than one candidate in the same (or a different) record can be
  // independently reviewed, so a single pending id would incorrectly
  // disable every other candidate's buttons while one is in flight.
  pendingId: string | null;
  setPendingId: (id: string | null) => void;
  onReviewed: (
    aiResponseId: number,
    masterUniversityId: string,
    reviewStatus: string,
    reviewStatusLabel: string,
  ) => void;
}) {
  const st = statusInfo(record);

  return (
    <li className="border-b border-[#F2F4F8]">
      {/* Collapsed row -- role="button"/tabIndex/onKeyDown, not a real <button>
          wrapper: the row already contains a real nested <button> (Profile,
          below), and a <button> can't legally contain another <button>. */}
      <div
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={onToggle}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggle();
          }
        }}
        className="flex items-center gap-4 py-3.5 px-5 cursor-pointer hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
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
            onClick={(e) => { e.stopPropagation(); onOpenProfile(); }}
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
                {record.ranked_candidates.map((c) => {
                  const candidateKey = c.master_university_id
                    ? `${record.ai_response_id}:${c.master_university_id}`
                    : null;
                  const isReviewed = c.review_status !== null;
                  const isPending = candidateKey !== null && pendingId === candidateKey;
                  const disabled = isReviewed || isPending;
                  const candidateStatus = candidateKey === null ? null : (() => {
                    if (c.review_status === "approved") return { label: c.review_status_label, colorClassName: "text-status-green" };
                    if (c.review_status === "flagged") return { label: c.review_status_label, colorClassName: "text-[#C51739]" };
                    return null;
                  })();
                  return (
                    <div key={c.rank} className="bg-white border border-[#E9EDF5] rounded-[9px] py-3.25 px-3.75">
                      <div className="flex flex-wrap items-baseline gap-2.5">
                        <span className="font-display text-[13.5px] font-semibold tracking-[-0.02em] text-ink-strong">{c.rank}. {c.university_name}</span>
                        <span className={`ml-auto text-[11px] font-semibold ${c.meets_threshold ? "text-brand-tint" : "text-status-amber"}`}>{c.confidence_label}</span>
                      </div>
                      <div className="mt-0.75 text-[10.5px] font-semibold tracking-[0.08em] uppercase text-[#A7AEBC]">{c.source_label}</div>
                      {c.justification && <p className="mt-2.25 mb-0 text-[12.5px] leading-[1.6] text-[#5A6577] text-pretty">{c.justification}</p>}
                      {candidateKey && (
                        <div className="mt-2.25 flex items-center gap-2">
                          <button
                            type="button"
                            disabled={disabled}
                            onClick={async (e) => {
                              e.stopPropagation();
                              setPendingId(candidateKey);
                              try {
                                const result = await api.reviewCandidate(record.ai_response_id, c.master_university_id!, "approved");
                                onReviewed(record.ai_response_id, c.master_university_id!, result.review_status, result.review_status_label);
                                toast.success(`${c.university_name} approved.`);
                              } catch (exc) {
                                toast.error(exc instanceof ApiError ? exc.message : String(exc));
                              } finally {
                                setPendingId(null);
                              }
                            }}
                            className={`inline-flex items-center gap-1.25 h-6.5 px-2.25 rounded-md border-0 bg-navy-deep text-white font-sans text-[11px] font-semibold hover:bg-[#17356E] ${disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer opacity-100"}`}
                          >
                            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
                            Approve
                          </button>
                          <button
                            type="button"
                            disabled={disabled}
                            onClick={async (e) => {
                              e.stopPropagation();
                              setPendingId(candidateKey);
                              try {
                                const result = await api.reviewCandidate(record.ai_response_id, c.master_university_id!, "flagged");
                                onReviewed(record.ai_response_id, c.master_university_id!, result.review_status, result.review_status_label);
                                toast.success(`${c.university_name} flagged.`);
                              } catch (exc) {
                                toast.error(exc instanceof ApiError ? exc.message : String(exc));
                              } finally {
                                setPendingId(null);
                              }
                            }}
                            className={`inline-flex items-center gap-1.25 h-6.5 px-2 rounded-md border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] font-sans text-[11px] font-semibold hover:bg-[#FBE3E8] hover:border-[#EFB9C4] ${disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer opacity-100"}`}
                          >
                            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1Z"></path><path d="M4 22v-7"></path></svg>
                            Flag
                          </button>
                          {candidateStatus && (
                            <span className={`text-[11px] font-semibold ${candidateStatus.colorClassName}`}>{candidateStatus.label}</span>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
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
          </div>
        </div>
      )}
    </li>
  );
}
