import type { UniversityDetail } from "@/lib/api";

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

export function ChunksCard({ detail }: { detail: UniversityDetail }) {
  const c = detail.chunks;
  const total = c.scraped + c.staging + c.flagged + c.superseded + c.orphaned + c.purge_failed;
  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Processed content
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          The pieces of text we&apos;ve broken this site into for matching, by state.
        </div>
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
    </section>
  );
}
