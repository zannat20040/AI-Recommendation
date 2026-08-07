import { useState } from "react";
import { api, type DiscoveredLink, type StaleWhitelistedLink } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { SmallButton } from "./SmallButton";
import { Tag } from "./Tag";
import type { RunFn } from "./types";

export function DiscoverPanel({ id, busy, run }: { id: string; busy: boolean; run: RunFn }) {
  const [siteUrl, setSiteUrl] = useState("");
  const [keywords, setKeywords] = useState("");
  const [candidates, setCandidates] = useState<DiscoveredLink[] | null>(null);
  const [stale, setStale] = useState<StaleWhitelistedLink[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);

  async function discover() {
    setDiscovering(true);
    setDiscoverError(null);
    setCandidates(null);
    setStale([]);
    setSelected(new Set());
    try {
      const result = await api.discoverLinks(id, siteUrl, keywords.trim() || null);
      setCandidates(result.links);
      setStale(result.stale_whitelisted);
    } catch (exc) {
      setDiscoverError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setDiscovering(false);
    }
  }

  function toggle(url: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(url)) next.delete(url);
      else next.add(url);
      return next;
    });
  }

  return (
    <div>
      <div className="text-[13px] font-semibold text-ink-strong">Find more pages</div>
      <div className="mt-0.75 mb-3 text-[12px] text-ink-faint">
        Give us a starting address and we&apos;ll suggest more pages from the same site.
      </div>
      <div className="flex flex-wrap gap-2.5 mb-2.5">
        <input
          value={siteUrl}
          onChange={(e) => setSiteUrl(e.target.value)}
          placeholder="https://university.ac.uk"
          className="flex-[1_1_240px] min-w-45 h-9.5 px-3 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
        />
        <input
          value={keywords}
          onChange={(e) => setKeywords(e.target.value)}
          placeholder="keywords, comma-separated (max 5)"
          className="flex-[1_1_220px] min-w-45 h-9.5 px-3 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
        />
        <button
          type="button"
          onClick={() => void discover()}
          disabled={discovering || siteUrl.trim() === ""}
          className={`h-9.5 px-4 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
            discovering || siteUrl.trim() === "" ? "opacity-50" : "opacity-100"
          }`}
        >
          {discovering ? "Discovering…" : "Discover"}
        </button>
      </div>
      {discoverError && (
        <p className="text-[12px] font-medium text-status-red-tint mb-2.5">
          {discoverError}
        </p>
      )}
      {stale.length > 0 && (
        <div className="rounded-badge border border-status-red/30 bg-status-red/10 p-3.5 mb-2.5">
          <div className="text-[12px] font-bold text-status-red-tint mb-2.5">
            Stale whitelisted links — direct probe confirmed they are gone
          </div>
          <div className="flex flex-col gap-2">
            {stale.map((link) => (
              <div
                key={link.id}
                className="flex flex-wrap items-center gap-2.5 text-[12px]"
              >
                <span className="whitespace-nowrap rounded-full py-0.5 px-2 text-[10.5px] font-semibold text-status-red bg-status-red/12">
                  {link.reason}
                </span>
                <span className="font-mono text-[11px] text-ink-muted break-all">
                  {link.url}
                </span>
                <div className="ml-auto">
                  <SmallButton
                    label="Remove"
                    onClick={() =>
                      confirmAction({
                        description:
                          "Remove this stale link? Its live chunks are flagged immediately (restorable, not deleted).",
                        confirmLabel: "Remove",
                        onConfirm: () =>
                          void run("Remove stale link", async () => {
                            const result = await api.removeUrl(id, link.id);
                            setStale((prev) => prev.filter((s) => s.id !== link.id));
                            return result;
                          }),
                      })
                    }
                    disabled={busy}
                    className="bg-white text-status-red border border-status-red-line"
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {candidates && (
        <>
          <div className="border border-[#E9EDF5] rounded-badge bg-white max-h-57.5 overflow-y-auto mb-2.5">
            {candidates.map((link) => (
              <label
                key={link.normalized_url}
                className="flex items-start gap-2.75 py-2.75 px-3.25 border-b border-[#F2F4F8] cursor-pointer hover:bg-[#F8FAFD]"
              >
                <input
                  type="checkbox"
                  checked={selected.has(link.url)}
                  disabled={link.already_whitelisted}
                  onChange={() => toggle(link.url)}
                  className="mt-0.5 h-3.75 w-3.75 accent-primary cursor-pointer"
                />
                <span className="min-w-0 flex flex-col gap-1.25">
                  <span className="font-mono text-[11.5px] text-ink-nav break-all">
                    {link.url}
                  </span>
                  {link.suggested_data_type && <Tag>{link.suggested_data_type}</Tag>}
                  {link.already_whitelisted && <Tag tone="brand">whitelisted</Tag>}
                </span>
              </label>
            ))}
          </div>
          <button
            type="button"
            disabled={busy || selected.size === 0}
            onClick={() =>
              void run("Add links", async () => {
                const result = await api.addWhitelistUrls(id, [...selected]);
                setCandidates(null);
                setSelected(new Set());
                return result;
              })
            }
            className={`h-8.5 px-3.5 rounded-[7px] border-0 font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-110 ${
              selected.size > 0 ? "bg-navy-deep text-white" : "bg-[#EEF0F5] text-[#A7AEBC]"
            } ${busy ? "opacity-50" : "opacity-100"}`}
          >
            Add {selected.size} selected to approved list
          </button>
        </>
      )}
    </div>
  );
}
