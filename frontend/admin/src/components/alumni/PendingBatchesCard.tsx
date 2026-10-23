import type { ReactNode } from "react";
import type { StagedBatch } from "@/lib/api";
import { SkeletonListRow } from "@/components/skeletons/Skeleton";

export function PendingBatchesCard({
  loading,
  batches,
  renderRow,
}: {
  loading: boolean;
  batches: StagedBatch[];
  renderRow: (batch: StagedBatch) => ReactNode;
}) {
  return (
    <div className="min-w-0 bg-white border border-[#EADFC4] rounded-xl">
      <div className="pt-3.75 px-5 pb-3.25 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">Awaiting review</div>
        <div className="mt-1 text-[12.5px] text-ink-faint max-w-[76ch] text-pretty">Confirm an outcome for these batches, or discard them.</div>
      </div>
      {loading ? (
        <div className="overflow-x-auto">
          <ul className="min-w-200">
            {Array.from({ length: 2 }).map((_, i) => (
              <SkeletonListRow key={i} actionCount={3} />
            ))}
          </ul>
        </div>
      ) : batches.length === 0 ? (
        <div className="py-12 px-5 text-center">
          <div className="font-display text-[15px] font-semibold text-ink-strong">Nothing pending — every batch has been reviewed</div>
          <div className="mt-1.25 text-[12.5px] text-ink-faint">Upload a new student&apos;s documents to get started.</div>
        </div>
      ) : (
        <div className="overflow-x-auto">
          {/* 2026-10 real fix: see StoredBatchesCard's own identical
              comment -- the row's real fixed-column minimum (~590px) was
              wider than the old 420px floor here too. */}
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
      )}
    </div>
  );
}
