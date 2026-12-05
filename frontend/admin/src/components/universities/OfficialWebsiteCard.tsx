import { useEffect, useState } from "react";
import { z } from "zod";
import { api } from "@/lib/api";
import type { RunFn } from "./types";

const WebsiteSchema = z
  .string()
  .trim()
  .url("Enter a full address, e.g. https://www.university.ac.uk")
  .refine((v) => /^https?:\/\//i.test(v), "Address must start with http:// or https://");

type StepState = "waiting" | "working" | "done" | "failed";
type Steps = { site: StepState; courses: StepState };

const STEP_LABEL: Record<StepState, string> = {
  waiting: "Waiting",
  working: "Working…",
  done: "Done",
  failed: "Failed",
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// The website is only a starting point to find course pages. It is stored on its
// own (never as a scraped link), so the root domain itself is never read or
// turned into chunks. Admission requirements are filled later from the courses.
export function OfficialWebsiteCard({
  id,
  busy,
  run,
}: {
  id: string;
  busy: boolean;
  run: RunFn;
}) {
  const [value, setValue] = useState("");
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [steps, setSteps] = useState<Steps | null>(null);
  const [note, setNote] = useState("");

  useEffect(() => {
    void api
      .getOfficialWebsite(id)
      .then((r) => {
        if (r.url) {
          setValue(r.url);
          setSaved(true);
        }
      })
      .catch(() => undefined);
  }, [id]);

  async function waitForDiscovery(): Promise<void> {
    for (let i = 0; i < 150; i++) {
      const st = await api.discoveryStatus(id);
      if (st.status === "done") {
        const r = st.report;
        setSteps((p) => (p ? { ...p, courses: "done" } : p));
        setNote(
          r?.sitemap_found
            ? `${r.candidates} pages found (${r.new} new). Open "Courses and intakes", accept the course pages and create the courses. Admission requirements are then filled from the courses.`
            : "No sitemap found on this site. Add course pages by hand in Courses and intakes.",
        );
        return;
      }
      if (st.status === "failed") {
        setSteps((p) => (p ? { ...p, courses: "failed" } : p));
        setNote(st.error ?? "Course search failed.");
        return;
      }
      await sleep(2000);
    }
    setSteps((p) => (p ? { ...p, courses: "failed" } : p));
    setNote("Still running after 5 minutes. Check Courses and intakes later.");
  }

  async function setUp() {
    const parsed = WebsiteSchema.safeParse(value);
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message ?? "Invalid address");
      return;
    }
    setError(null);
    setNote("");
    setSteps({ site: "working", courses: "waiting" });
    await run("Official website setup finished", async () => {
      try {
        await api.setOfficialWebsite(id, parsed.data);
        setSaved(true);
        setSteps({ site: "done", courses: "working" });
      } catch (exc) {
        setSteps({ site: "failed", courses: "waiting" });
        throw exc;
      }
      await api.startDiscovery(id, null);
      await waitForDiscovery();
      return {};
    });
  }

  const rows: { key: keyof Steps; title: string }[] = [
    { key: "site", title: "Save the website" },
    { key: "courses", title: "Find the course pages" },
  ];

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Official website
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Add the university&apos;s website once. We use it only to find its course pages; the website
          itself is not scraped. Everything else comes from the courses.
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
            {saved ? "Find course pages again" : "Set up automatically"}
          </button>
        </div>
        {error && <div className="mt-2 text-[12px] text-red-600">{error}</div>}
        {steps && (
          <ol className="mt-4 m-0 p-0 list-none flex flex-col gap-2">
            {rows.map((r) => (
              <li key={r.key} className="text-[13px] text-ink-strong">
                {r.title}: <span className="font-semibold">{STEP_LABEL[steps[r.key]]}</span>
              </li>
            ))}
            {note && <li className="text-[12px] text-ink-faint">{note}</li>}
          </ol>
        )}
      </div>
    </section>
  );
}
