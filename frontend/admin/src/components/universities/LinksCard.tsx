import { api, type WhitelistUrlRow } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { StatusPill } from "./StatusPill";
import { SmallButton } from "./SmallButton";
import { DiscoverPanel } from "./DiscoverPanel";
import type { RunFn } from "./types";

export function LinksCard({
  id,
  whitelist,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  whitelist: WhitelistUrlRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<number>;
  onToggle: (urlId: number) => void;
}) {
  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Approved web pages
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Pages we&apos;re allowed to read from for this university.
        </div>
      </div>
      {whitelist.length > 0 && (
        <div className="flex flex-col">
          {whitelist.map((row, i) => (
            <div
              key={row.id}
              className={`flex flex-wrap items-center gap-3 py-3 px-5 ${i < whitelist.length - 1 ? "border-b border-[#F2F4F8]" : ""}`}
            >
              {row.status === "active" && (
                <input
                  type="checkbox"
                  aria-label={`select ${row.url} for scrape`}
                  checked={selected.has(row.id)}
                  onChange={() => onToggle(row.id)}
                  className="h-3.75 w-3.75 flex-none accent-primary cursor-pointer"
                />
              )}
              <span className="flex-[1_1_260px] min-w-0 font-mono text-[11.5px] text-[#2563C9] overflow-hidden text-ellipsis whitespace-nowrap">
                {row.url}
              </span>
              {row.last_scrape_error && (
                <span className="text-[11px] text-status-red-tint">
                  last scrape failed: {row.last_scrape_error}
                </span>
              )}
              <StatusPill status={row.status} />
              {row.status === "active" ? (
                <SmallButton
                  label="Remove"
                  onClick={() =>
                    confirmAction({
                      description:
                        "Remove this link? Its live chunks are flagged immediately and staged chunks are retired (restorable, not deleted).",
                      confirmLabel: "Remove",
                      onConfirm: () => run("Remove link", () => api.removeUrl(id, row.id)),
                    })
                  }
                  disabled={busy}
                  className="bg-white text-status-red border border-status-red-line"
                />
              ) : (
                <SmallButton
                  label="Restore"
                  onClick={() => run("Restore link", () => api.restoreUrl(id, row.id))}
                  disabled={busy}
                  className="bg-transparent text-ink-muted border border-line"
                />
              )}
            </div>
          ))}
        </div>
      )}
      <div className="py-4.5 px-5 bg-surface-subtle border-t border-[#EEF0F5]">
        <DiscoverPanel id={id} busy={busy} run={run} />
      </div>
    </section>
  );
}
