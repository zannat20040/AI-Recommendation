import { useState } from "react";
import { z } from "zod";
import { api, type WhitelistUrlRow } from "@/lib/api";
import type { RunFn } from "./types";

const WebsiteSchema = z
  .string()
  .trim()
  .url("Enter a full address, e.g. https://www.university.ac.uk")
  .refine((v) => /^https?:\/\//i.test(v), "Address must start with http:// or https://");

// One input drives the setup: the official website is saved as the first
// whitelisted link, the course sitemap discovery starts on its own, and the
// site is scraped so the requirement fields below fill in as "needs review".
export function OfficialWebsiteCard({
  id,
  whitelist,
  busy,
  run,
}: {
  id: string;
  whitelist: WhitelistUrlRow[];
  busy: boolean;
  run: RunFn;
}) {
  const current = whitelist.find((w) => w.status === "active")?.url ?? "";
  const [value, setValue] = useState(current);
  const [error, setError] = useState<string | null>(null);

  async function setUp() {
    const parsed = WebsiteSchema.safeParse(value);
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message ?? "Invalid address");
      return;
    }
    setError(null);
    const url = parsed.data;
    await run("Setting up from the official website", async () => {
      if (!whitelist.some((w) => w.url === url)) await api.addWhitelistUrls(id, [url]);
      await api.startDiscovery(id, url);
      const fresh = await api.getUniversity(id);
      const row = fresh.whitelist.find((w) => w.url === url && w.status === "active");
      if (row) await api.scrape(id, { url_ids: [row.id] });
    });
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Official website
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Add the university&apos;s website once. We find its course pages, read the admission
          requirements, and queue them for your review.
        </div>
        <div className="mt-3 flex flex-wrap gap-2.5">
          <input
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="https://www.university.ac.uk"
            className="flex-[1_1_320px] min-w-45 h-9.5 px-3 rounded-[7px] border border-line bg-white font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
          />
          <button
            type="button"
            disabled={busy || value.trim() === ""}
            onClick={() => void setUp()}
            className="h-9.5 px-4 rounded-[7px] border-0 bg-primary text-white text-[13px] font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {current ? "Re-run setup" : "Set up automatically"}
          </button>
        </div>
        {error && <div className="mt-2 text-[12px] text-red-600">{error}</div>}
      </div>
    </section>
  );
}
