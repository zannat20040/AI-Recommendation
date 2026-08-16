import type { ReactNode } from "react";
import type { StagedBatch } from "@/lib/api";
import { SkeletonListRow } from "@/components/skeletons/Skeleton";

export function StoredBatchesCard({
  loading,
  batches,
  totalCount,
  renderRow,
  currentPage,
  totalPages,
  onPageChange,
  narrow,
}: {
  loading: boolean;
  batches: StagedBatch[];
  totalCount: number;
  renderRow: (batch: StagedBatch) => ReactNode;
  currentPage: number;
  totalPages: number;
  onPageChange: (page: number | ((p: number) => number)) => void;
  narrow: boolean;
}) {
  const PER_PAGE = 4;
  return (
    <div className="min-w-0 bg-white border border-line rounded-xl">
      <div className="pt-3.75 px-5 pb-3.25 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">Recently stored</div>
        <div className="mt-1 text-[12.5px] text-ink-faint max-w-[76ch] text-pretty">A document found after storage can be added to its batch — that reopens it for review and updates the existing record instead of creating a duplicate. If the profile was deleted, confirming an outcome creates a new record.</div>
      </div>
      {loading ? (
        <ul>
          {Array.from({ length: 3 }).map((_, i) => (
            <SkeletonListRow key={i} actionCount={2} />
          ))}
        </ul>
      ) : totalCount === 0 ? (
        <div className="py-12 px-5 text-center">
          <div className="font-display text-[15px] font-semibold text-ink-strong">No batches match this filter</div>
          <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
        </div>
      ) : (
        <>
          <div className="overflow-x-auto">
            <div className="min-w-105">
              <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle">
                <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Batch</span>
                <span className="hidden sm:block sm:w-44 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Files</span>
                <span className="w-26 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
                <span className="w-55 flex-none" />
              </div>
              <ul>{batches.map((batch) => renderRow(batch))}</ul>
            </div>
          </div>
          {totalCount > 0 && (
            <div
              className={`fixed right-0 bottom-0 z-15 flex flex-wrap items-center gap-3 py-3 px-[clamp(16px,3vw,32px)] bg-white/92 backdrop-blur-[10px] border-t border-line ${narrow ? "left-17.5" : "left-62.5"}`}
            >
              <span className="text-[12.5px] text-ink-faint">
                Showing {Math.min((currentPage - 1) * PER_PAGE + 1, totalCount)}–{Math.min(currentPage * PER_PAGE, totalCount)} of {totalCount} batches
              </span>
              <div className="ml-auto flex items-center gap-1.5">
                <button
                  type="button" title="Previous" aria-label="Previous page" disabled={currentPage <= 1}
                  onClick={() => onPageChange((p) => Math.max(1, p - 1))}
                  className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage > 1 ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
                </button>
                {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
                  <button key={n} type="button" onClick={() => onPageChange(n)}
                    className={`min-w-7.5 h-7.5 px-2.25 rounded-md border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
                      n === currentPage ? "border-navy-deep bg-navy-deep text-white" : "border-line bg-white text-ink-nav"
                    }`}
                  >{n}</button>
                ))}
                <button
                  type="button" title="Next" aria-label="Next page" disabled={currentPage >= totalPages}
                  onClick={() => onPageChange((p) => Math.min(totalPages, p + 1))}
                  className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage < totalPages ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
                >
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m9 18 6-6-6-6"></path></svg>
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
