import type { ReactNode } from "react";
import type { StagedBatch } from "@/lib/api";
import { SkeletonListRow } from "@/components/skeletons/Skeleton";

export function StoredBatchesCard({
  loading,
  batches,
  totalCount,
  renderRow,
}: {
  loading: boolean;
  batches: StagedBatch[];
  totalCount: number;
  renderRow: (batch: StagedBatch) => ReactNode;
}) {
  return (
    <div className="min-w-0 bg-white border border-line rounded-xl">
      <div className="pt-3.75 px-5 pb-3.25 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">Recently stored</div>
        <div className="mt-1 text-[12.5px] text-ink-faint max-w-[76ch] text-pretty">A document found after storage can be added to its batch — that reopens it for review and updates the existing record instead of creating a duplicate. If the profile was deleted, confirming an outcome creates a new record.</div>
      </div>
      {loading ? (
        <div className="overflow-x-auto">
          <ul className="min-w-200">
            {Array.from({ length: 3 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={2} />
            ))}
          </ul>
        </div>
      ) : totalCount === 0 ? (
        <div className="py-12 px-5 text-center">
          <div className="font-display text-[15px] font-semibold text-ink-strong">No batches match this filter</div>
          <div className="mt-1.25 text-[12.5px] text-ink-faint">Try another tab or clear the search.</div>
        </div>
      ) : (
        <>
          <div className="overflow-x-auto">
            {/* 2026-10 real fix: the row's own fixed-width columns (Files
                w-44 + Status w-26 + actions w-55, plus gaps/padding) alone
                already need ~590px -- the old min-w-105 (420px) floor was
                narrower than the row's real minimum content width, so the
                browser clipped content at the viewport edge instead of
                giving this region something wide enough to actually
                scroll through. 200 (800px) leaves real room for the Batch
                name column too. */}
            <div className="min-w-200">
              <div className="flex items-center gap-4 py-2.5 px-5 border-b border-[#EEF0F5] bg-surface-subtle">
                <span className="flex-1 min-w-0 text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Batch</span>
                <span className="w-44 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Files</span>
                <span className="w-26 flex-none text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Status</span>
                <span className="w-55 flex-none" />
              </div>
              <ul>{batches.map((batch) => renderRow(batch))}</ul>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
