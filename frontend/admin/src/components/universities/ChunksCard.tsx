import { useState } from "react";
import { api, type UniversityDetail } from "@/lib/api";
import { SmallButton } from "./SmallButton";
import type { RunFn } from "./types";

const CHUNK_TILES: {
  key: keyof UniversityDetail["chunks"];
  label: string;
  dotClassName: string;
  textClassName: string;
}[] = [
  { key: "scraped", label: "Live", dotClassName: "bg-status-green-dot", textClassName: "text-status-green" },
  { key: "staging", label: "Staging (awaiting cutover)", dotClassName: "bg-brand", textClassName: "text-brand" },
  { key: "flagged", label: "Flagged (awaiting purge)", dotClassName: "bg-health-amber", textClassName: "text-status-amber" },
  { key: "superseded", label: "Superseded (awaiting purge)", dotClassName: "bg-[#C2810B]", textClassName: "text-status-amber" },
  { key: "orphaned", label: "Orphaned (no vector)", dotClassName: "bg-status-red", textClassName: "text-status-red" },
  { key: "purge_failed", label: "Purge retry pending", dotClassName: "bg-[#DB2777]", textClassName: "text-status-red" },
];

export function ChunksCard({
  id,
  detail,
  busy,
  run,
}: {
  id: string;
  detail: UniversityDetail;
  busy: boolean;
  run: RunFn;
}) {
  const c = detail.chunks;
  const total = c.scraped + c.staging + c.flagged + c.superseded + c.orphaned + c.purge_failed;
  const retryable = detail.retryable_chunks;
  const [showRetryable, setShowRetryable] = useState(false);
  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div>
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Processed content
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            The pieces of text we&apos;ve broken this site into for matching, by state.
          </div>
        </div>
        {retryable.length > 0 && (
          <button
            type="button"
            onClick={() => setShowRetryable((v) => !v)}
            className="ml-auto inline-flex items-center gap-1.5 h-8 px-3 rounded-full border border-status-red-line bg-status-red/10 text-status-red text-[12px] font-semibold cursor-pointer whitespace-nowrap"
          >
            {retryable.length} need{retryable.length === 1 ? "s" : ""} sync retry
          </button>
        )}
      </div>
      {total === 0 ? (
        <p className="p-5 text-[13px] text-ink-muted">
          No chunks yet — run a scrape.
        </p>
      ) : (
        <div className="py-4.5 px-5 grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-3">
          {CHUNK_TILES.map((tile) => (
            <div
              key={tile.key}
              className="border border-[#E9EDF5] rounded-badge py-3 px-3.25 bg-surface-subtle"
            >
              <div className="flex items-center gap-1.75">
                <span className={`h-1.5 w-1.5 flex-none rounded-full ${tile.dotClassName}`} />
                <span className="text-[11px] font-semibold text-ink-muted text-pretty">
                  {tile.label}
                </span>
              </div>
              <div className={`mt-1.75 font-display text-[20px] font-bold tracking-[-0.03em] text-ink-strong`}>
                {c[tile.key]}
              </div>
            </div>
          ))}
        </div>
      )}
      {showRetryable && retryable.length > 0 && (
        <div className="border-t border-line flex flex-col">
          {retryable.map((chunk, i) => (
            <div
              key={chunk.chunk_id}
              className={`flex flex-wrap items-center gap-3 py-3 px-5 ${i < retryable.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
            >
              <div className="flex-[1_1_260px] min-w-0">
                <div className="flex flex-wrap items-center gap-2.25">
                  <span className="font-mono text-[11px] text-ink-subtle">chunk-{chunk.chunk_id}</span>
                  {chunk.data_type && (
                    <span className="text-[11px] font-semibold text-ink-muted">{chunk.data_type}</span>
                  )}
                </div>
                <p className="mt-1 text-[12.5px] text-ink-faint text-pretty">{chunk.preview}</p>
              </div>
              <SmallButton
                label="Retry sync"
                onClick={() => run("Retry sync", () => api.retryChunkSync(id, chunk.chunk_id))}
                disabled={busy}
                className="bg-white text-primary border border-[#D6E0F3]"
              />
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
