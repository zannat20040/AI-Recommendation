import { useEffect, useState } from "react";
import { z } from "zod";
import { ApiError, api } from "@/lib/api";
import type { RunFn } from "./types";

const WebsiteSchema = z
  .string()
  .trim()
  .url("Enter a full address, e.g. https://www.university.ac.uk")
  .refine((v) => /^https?:\/\//i.test(v), "Address must start with http:// or https://");

type StepState = "waiting" | "working" | "done" | "failed";
type Steps = { site: StepState; courses: StepState; accept: StepState; create: StepState };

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

  const patch = (p: Partial<Steps>) => setSteps((prev) => (prev ? { ...prev, ...p } : prev));

  // Returns true when course pages were found and the next steps may run.
  // Says what the server's one worker is busy with, so a wait can be told from a crash.
  async function queueNote(): Promise<string> {
    try {
      const w = await api.workerStatus();
      const busy = w.runs.filter((r) => r.working_now && r.university_id !== id);
      const own = w.runs.find((r) => r.working_now && r.university_id === id);
      const parts: string[] = [];
      if (busy.length > 0) {
        parts.push(`updating ${busy.map((r) => r.university_name).join(", ")}`);
      }
      if (own) parts.push("updating this university's courses");
      const line = w.jobs_in_line > 0 ? ` ${w.jobs_in_line} job(s) are in line.` : "";
      if (parts.length === 0) {
        return `Waiting for the server worker.${line} If this does not start in a few minutes, the worker may be down.`;
      }
      return `Waiting for the server: it is ${parts.join(" and ")}.${line} This search starts by itself, within about 5 minutes.`;
    } catch {
      return "Waiting for the server: another update is using it. This search starts by itself.";
    }
  }

  async function waitForDiscovery(): Promise<boolean> {
    for (let i = 0; i < 150; i++) {
      const st = await api.discoveryStatus(id);
      if (st.status === "done") {
        const r = st.report;
        patch({ courses: "done" });
        if (r?.sitemap_found) {
          setNote(`${r.candidates} pages found (${r.new} new).`);
          return true;
        }
        setNote("No sitemap found on this site. Add course pages by hand in Courses and intakes.");
        return false;
      }
      if (st.status === "failed") {
        patch({ courses: "failed" });
        setNote(st.error ?? "Course search failed.");
        return false;
      }
      setNote(st.status === "queued" ? await queueNote() : "Searching the website...");
      await sleep(2000);
    }
    patch({ courses: "failed" });
    setNote("Still running after 5 minutes. Check Courses and intakes later.");
    return false;
  }

  // The run takes in every course and general page that was found, then creates the courses.
  async function createCourses(): Promise<void> {
    patch({ accept: "done", create: "working" });
    try {
      await api.createRun(id, { mode: "ingest", auto: true });
    } catch (exc) {
      if (exc instanceof ApiError) {
        patch({ create: "done" });
        setNote(`No new course pages to create courses from (${exc.message}).`);
        return;
      }
      throw exc;
    }
    for (let i = 0; i < 600; i++) {
      await sleep(3000);
      const run = await api.latestRun(id);
      if (!run) continue;
      const c = run.counts;
      const progress = Object.entries(c).map(([k, v]) => `${v} ${k.replaceAll("_", " ")}`).join(", ");
      setNote(`Creating courses: ${progress}`);
      if (run.status === "completed" || run.status === "completed_with_errors" || run.status === "cancelled") {
        patch({ create: run.status === "cancelled" ? "failed" : "done" });
        const paste = c.needs_paste ?? 0;
        setNote(
          `Courses created (${progress}).` +
            (paste > 0 ? ` ${paste} page(s) have too little text: paste it in Courses and intakes.` : "") +
            " Admission requirements are proposed from the courses in Fact-check review below.",
        );
        return;
      }
      if (run.status === "paused") {
        patch({ create: "failed" });
        setNote(`Paused: ${run.pause_reason ?? "AI quota used up"}. It resumes automatically, or open Courses and intakes.`);
        return;
      }
    }
    patch({ create: "failed" });
    setNote("Still running. Follow it in Courses and intakes.");
  }

  async function setUp() {
    const parsed = WebsiteSchema.safeParse(value);
    if (!parsed.success) {
      setError(parsed.error.issues[0]?.message ?? "Invalid address");
      return;
    }
    setError(null);
    setNote("");
    setSteps({ site: "working", courses: "waiting", accept: "waiting", create: "waiting" });
    await run("Official website setup finished", async () => {
      try {
        await api.setOfficialWebsite(id, parsed.data);
        setSaved(true);
        setSteps({ site: "done", courses: "working", accept: "waiting", create: "waiting" });
      } catch (exc) {
        setSteps({ site: "failed", courses: "waiting", accept: "waiting", create: "waiting" });
        throw exc;
      }
      await api.startDiscovery(id, null);
      if (await waitForDiscovery()) await createCourses();
      return {};
    });
  }

  const rows: { key: keyof Steps; title: string }[] = [
    { key: "site", title: "Save the website" },
    { key: "courses", title: "Find the course pages" },
    { key: "accept", title: "Accept the course pages" },
    { key: "create", title: "Create the courses" },
  ];

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Official website
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Add the university&apos;s website once. We find its course pages, create the courses from them
          and propose the admission requirements for your review. The website itself is not scraped.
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
