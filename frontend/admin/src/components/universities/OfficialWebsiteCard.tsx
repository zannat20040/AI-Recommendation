import { useState } from "react";
import { z } from "zod";
import { api, type WhitelistUrlRow } from "@/lib/api";
import { SCRAPE_MAX_POLL_ATTEMPTS, pollTaskUntilTerminal } from "@/lib/pollTask";
import type { RunFn } from "./types";

const WebsiteSchema = z
  .string()
  .trim()
  .url("Enter a full address, e.g. https://www.university.ac.uk")
  .refine((v) => /^https?:\/\//i.test(v), "Address must start with http:// or https://");

// One input drives the setup: the official website is saved as the first
// whitelisted link, the course sitemap discovery starts on its own, and the
// site is scraped so the requirement fields below fill in as "needs review".
type StepState = "waiting" | "working" | "done" | "failed";
type Steps = { site: StepState; courses: StepState; requirements: StepState };
type Notes = { courses: string; requirements: string };

const STEP_LABEL: Record<StepState, string> = {
  waiting: "Waiting",
  working: "Working…",
  done: "Done",
  failed: "Failed",
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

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
  const [steps, setSteps] = useState<Steps | null>(null);
  const [notes, setNotes] = useState<Notes>({ courses: "", requirements: "" });

  function mark(patch: Partial<Steps>, note?: Partial<Notes>) {
    setSteps((prev) => (prev ? { ...prev, ...patch } : prev));
    if (note) setNotes((prev) => ({ ...prev, ...note }));
  }

  async function waitForDiscovery(): Promise<void> {
    for (let i = 0; i < 150; i++) {
      const st = await api.discoveryStatus(id);
      if (st.status === "done") {
        const r = st.report;
        mark(
          { courses: "done" },
          {
            courses: r?.sitemap_found
              ? `${r.candidates} pages found (${r.new} new). Open "Courses and intakes" to accept them.`
              : "No sitemap found on this site. Add course pages by hand in Courses and intakes.",
          },
        );
        return;
      }
      if (st.status === "failed") {
        mark({ courses: "failed" }, { courses: st.error ?? "Course search failed." });
        return;
      }
      await sleep(2000);
    }
    mark({ courses: "failed" }, { courses: "Still running after 5 minutes. Check Courses and intakes later." });
  }

  async function scrapeSite(url: string): Promise<void> {
    const fresh = await api.getUniversity(id);
    const row = fresh.whitelist.find((w) => w.url === url && w.status === "active");
    if (!row) {
      mark({ requirements: "failed" }, { requirements: "The website was not saved." });
      return;
    }
    const { task_id } = await api.scrape(id, { url_ids: [row.id] });
    const outcome = await pollTaskUntilTerminal(task_id, SCRAPE_MAX_POLL_ATTEMPTS);
    if (outcome.kind === "success") {
      mark(
        { requirements: "done" },
        { requirements: "Website read. Check the fields marked \"needs your review\" in Admission requirements below." },
      );
    } else {
      mark(
        { requirements: "failed" },
        {
          requirements:
            outcome.kind === "failure" ? outcome.error : "Taking longer than expected; it may still finish.",
        },
      );
    }
  }

  async function setUp() {
    const parsed = WebsiteSchema.safeParse(value);
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message ?? "Invalid address");
      return;
    }
    setError(null);
    const url = parsed.data;
    setNotes({ courses: "", requirements: "" });
    setSteps({ site: "working", courses: "waiting", requirements: "waiting" });
    await run("Official website setup finished", async () => {
      try {
        if (!whitelist.some((w) => w.url === url)) await api.addWhitelistUrls(id, [url]);
        mark({ site: "done", courses: "working", requirements: "working" });
      } catch (exc) {
        mark({ site: "failed" }, { courses: exc instanceof Error ? exc.message : String(exc) });
        throw exc;
      }
      await api.startDiscovery(id, url);
      await Promise.all([
        waitForDiscovery(),
        scrapeSite(url).catch((exc: unknown) =>
          mark(
            { requirements: "failed" },
            { requirements: exc instanceof Error ? exc.message : String(exc) },
          ),
        ),
      ]);
      return {};
    });
  }

  const rows: { key: keyof Steps; title: string; note: string }[] = [
    { key: "site", title: "Save the website", note: "" },
    { key: "courses", title: "Find the course pages", note: notes.courses },
    { key: "requirements", title: "Read admission requirements", note: notes.requirements },
  ];

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Official website
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Add the university&apos;s website once. We find its course pages and read the admission
          requirements. You review the results; nothing goes live by itself.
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
            {current ? "Run again" : "Set up automatically"}
          </button>
        </div>
        {error && <div className="mt-2 text-[12px] text-red-600">{error}</div>}
        {steps && (
          <ol className="mt-4 m-0 p-0 list-none flex flex-col gap-2">
            {rows.map((r) => (
              <li key={r.key} className="flex flex-col text-[13px]">
                <span className="text-ink-strong">
                  {r.title}: <span className="font-semibold">{STEP_LABEL[steps[r.key]]}</span>
                </span>
                {r.note && <span className="text-[12px] text-ink-faint">{r.note}</span>}
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
