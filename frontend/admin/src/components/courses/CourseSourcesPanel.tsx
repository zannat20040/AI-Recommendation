"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type DiscoveredUrl, type DiscoveryStatus, type Run, type RunItem } from "@/lib/api";
import { Btn, Card, Pill, inputCls } from "./ui";

const ACTIVE = ["queued", "running"];
const PROBLEMS_PER_PAGE = 5;

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof Error ? err.message : "Request failed";
}

export function CourseSourcesPanel({ uid, onCatalogChanged }: { uid: string; onCatalogChanged: () => void }) {
  const [discovery, setDiscovery] = useState<DiscoveryStatus>({ status: "idle" });
  const [found, setFound] = useState<DiscoveredUrl[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [problems, setProblems] = useState<RunItem[]>([]);
  const [problemPage, setProblemPage] = useState(0);
  const [pasteText, setPasteText] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);
  const [oneLink, setOneLink] = useState("");

  const loadFound = useCallback(async () => {
    const page = await api.listDiscovered(uid, "new", "course_detail", 100, 0);
    const accepted = await api.listDiscovered(uid, "accepted", "course_detail", 100, 0);
    setFound([...page.items, ...accepted.items]);
  }, [uid]);

  const loadRun = useCallback(async () => {
    const latest = await api.latestRun(uid);
    setRun(latest);
    if (latest) {
      const done = await api.runItems(uid, latest.id, "done");
      const n = (key: string) => done.reduce((t, i) => t + (typeof i.result[key] === "number" ? (i.result[key] as number) : 0), 0);
      const same = done.filter((i) => i.result.unchanged === true).length;
      const parts = [
        same ? `${same} page(s) unchanged, kept as they were` : "",
        n("intakes_updated") ? `${n("intakes_updated")} intake(s) updated (${n("fields_changed")} field(s) replaced by newer text)` : "",
        n("intakes_unchanged") ? `${n("intakes_unchanged")} intake(s) read again, nothing new, kept` : "",
        n("intakes_created") ? `${n("intakes_created")} new intake(s)` : "",
        n("courses_created") ? `${n("courses_created")} new course(s)` : "",
      ].filter(Boolean);
      setSummary(parts.length ? parts.join(" · ") : null);
    } else {
      setSummary(null);
    }
    return latest;
  }, [uid]);

  const pasteCount = run?.counts.needs_paste ?? 0;
  const skippedCount = run?.counts.skipped ?? 0;
  const problemTotal = pasteCount + skippedCount;
  const problemPages = Math.max(1, Math.ceil(problemTotal / PROBLEMS_PER_PAGE));

  useEffect(() => {
    if (problemPage > problemPages - 1) setProblemPage(problemPages - 1);
  }, [problemPage, problemPages]);

  useEffect(() => {
    if (!run || problemTotal === 0) {
      setProblems([]);
      return;
    }
    let cancelled = false;
    const offset = problemPage * PROBLEMS_PER_PAGE;
    void (async () => {
      const paste = offset < pasteCount ? await api.runItems(uid, run.id, "needs_paste", PROBLEMS_PER_PAGE, offset) : [];
      const room = PROBLEMS_PER_PAGE - paste.length;
      const skipped = room > 0 && skippedCount > 0
        ? await api.runItems(uid, run.id, "skipped", room, Math.max(0, offset - pasteCount))
        : [];
      if (!cancelled) setProblems([...paste, ...skipped]);
    })().catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [uid, run, problemPage, problemTotal, pasteCount, skippedCount]);

  useEffect(() => {
    void loadFound().catch(() => undefined);
    void loadRun().catch(() => undefined);
    void api.discoveryStatus(uid).then(setDiscovery).catch(() => undefined);
  }, [uid, loadFound, loadRun]);

  // light polling only while something is actually running
  useEffect(() => {
    const searching = discovery.status === "queued" || discovery.status === "running";
    const running = searching || (run !== null && ACTIVE.includes(run.status));
    if (!running) return;
    const timer = setInterval(() => {
      void (async () => {
        if (searching) {
          const status = await api.discoveryStatus(uid);
          setDiscovery(status);
          if (status.status !== "queued" && status.status !== "running") void loadFound();
        }
        if (run && ACTIVE.includes(run.status)) {
          const latest = await loadRun();
          if (latest && !ACTIVE.includes(latest.status)) onCatalogChanged();
        }
      })().catch(() => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [discovery.status, run, uid, loadFound, loadRun, onCatalogChanged]);

  async function guard(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      toast.error(message(err));
    } finally {
      setBusy(false);
    }
  }

  const accept = (ids: number[], state: "accepted" | "ignored") =>
    guard(async () => {
      await api.setDiscoveredState(uid, ids, state);
      await loadFound();
    });

  const newOnes = found.filter((f) => f.state === "new");
  const acceptedOnes = found.filter((f) => f.state === "accepted");
  const active = run !== null && ACTIVE.includes(run.status);

  return (
    <Card
      title="Course pages"
    >
      <div className="space-y-5">
        {newOnes.length + acceptedOnes.length > 0 && (
          <div>
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-semibold text-ink-nav">
                Course pages ({newOnes.length} to review, {acceptedOnes.length} accepted)
              </p>
              <div className="flex gap-2">
                {newOnes.length > 0 && (
                  <Btn disabled={busy} onClick={() => void accept(newOnes.map((n) => n.id), "accepted")}>
                    Accept all new
                  </Btn>
                )}
                <Btn
                  tone="primary"
                  disabled={busy || active || acceptedOnes.length === 0}
                  onClick={() =>
                    void guard(async () => {
                      setRun(await api.createRun(uid, { mode: "ingest" }));
                    })
                  }
                >
                  Create courses from accepted pages
                </Btn>
              </div>
            </div>
            <ul className="max-h-64 divide-y divide-line overflow-y-auto rounded-badge border border-line">
              {found.map((item) => (
                <li key={item.id} className="flex items-center justify-between gap-3 px-3 py-2 text-xs">
                  <span className="min-w-0 flex-1 truncate" title={item.url}>
                    <span className="font-semibold text-ink">{item.course_name_hint ?? "Course"}</span>{" "}
                    <a href={item.url} target="_blank" rel="noreferrer" className="text-ink-subtle underline hover:text-ink">{item.url}</a>
                  </span>
                  {item.state === "accepted" ? (
                    <Pill tone="green">accepted</Pill>
                  ) : (
                    <span className="flex gap-1">
                      <Btn disabled={busy} onClick={() => void accept([item.id], "accepted")}>Accept</Btn>
                      <Btn disabled={busy} onClick={() => void accept([item.id], "ignored")}>Ignore</Btn>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="border-t border-line pt-4">
          <p className="mb-1 text-xs font-semibold text-ink-nav">Scrape one link manually</p>
          <div className="flex flex-wrap gap-2">
            <input
              className={`${inputCls} min-w-0 flex-1`}
              placeholder="https://… one course page. Only this link goes through the flow."
              value={oneLink}
              onChange={(e) => setOneLink(e.target.value)}
            />
            <Btn
              tone="primary"
              disabled={busy || active || !/^https?:\/\/\S+$/.test(oneLink.trim())}
              onClick={() =>
                void guard(async () => {
                  setRun(await api.createRun(uid, { mode: "ingest", page_url: oneLink.trim() }));
                  setOneLink("");
                })
              }
            >
              Scrape this link
            </Btn>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-line pt-4">
          <Btn
            disabled={busy || active}
            onClick={() =>
              void guard(async () => {
                setRun(await api.createRun(uid, { mode: "refresh" }));
              })
            }
          >
            Refresh every course page
          </Btn>
          {run && (
            <span className="text-xs text-ink-muted">
              {Object.entries(run.counts).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ")}
            </span>
          )}
          {summary && !active && <span className="basis-full text-xs text-ink-muted">What the last check found: {summary}.</span>}
          {run?.status === "paused" && (
            <>
              <span className="text-xs text-status-amber">{run.pause_reason}</span>
              <Btn disabled={busy} onClick={() => void guard(async () => setRun(await api.resumeRun(uid, run.id, false)))}>
                Resume
              </Btn>
            </>
          )}
          {run?.status === "completed_with_errors" && run.counts.skipped ? (
            <Btn disabled={busy} onClick={() => void guard(async () => setRun(await api.resumeRun(uid, run.id, true)))}>
              Retry skipped
            </Btn>
          ) : null}
          {run && (active || run.status === "paused") && (
            <Btn tone="danger" disabled={busy} onClick={() => void guard(async () => setRun(await api.cancelRun(uid, run.id)))}>
              Cancel run
            </Btn>
          )}
        </div>
        {run?.result?.pdf_ids ? (
          <p className="text-xs text-ink-muted">
            Updated course data is waiting in staging. Students see it only after you cut over this university.
          </p>
        ) : null}

        {problemTotal > 0 && run && (
          <div className="space-y-3 border-t border-line pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-semibold text-ink-nav">
                Pages needing attention ({problemTotal} in total, showing {problemPage * PROBLEMS_PER_PAGE + 1}-
                {Math.min(problemTotal, problemPage * PROBLEMS_PER_PAGE + PROBLEMS_PER_PAGE)})
              </p>
              <div className="flex items-center gap-2 text-xs text-ink-subtle">
                <Btn disabled={problemPage === 0} onClick={() => setProblemPage((p) => Math.max(0, p - 1))}>Previous</Btn>
                <span>Page {problemPage + 1} of {problemPages}</span>
                <Btn disabled={problemPage >= problemPages - 1} onClick={() => setProblemPage((p) => p + 1)}>Next</Btn>
              </div>
            </div>
            {problems.map((item) => (
              <div key={item.id} className="rounded-badge border border-line p-3">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <a href={item.url} target="_blank" rel="noreferrer" className="min-w-0 truncate text-ink-subtle underline hover:text-ink" title={item.url}>{item.url}</a>
                  <Pill tone={item.state === "needs_paste" ? "amber" : "red"}>
                    {item.state === "needs_paste" ? "paste the page text" : `skipped: ${item.error_class}`}
                  </Pill>
                </div>
                <textarea
                  rows={4}
                  className={inputCls}
                  placeholder="Open the page in your browser, copy its text, paste it here"
                  value={pasteText[item.id] ?? ""}
                  onChange={(e) => setPasteText((prev) => ({ ...prev, [item.id]: e.target.value }))}
                />
                <div className="mt-2">
                  <Btn
                    tone="primary"
                    disabled={busy || (pasteText[item.id] ?? "").trim().length < 200}
                    onClick={() =>
                      void guard(async () => {
                        await api.pasteRunItem(uid, run.id, item.id, pasteText[item.id] ?? "");
                        toast.success("Page processed");
                        await loadRun();
                        onCatalogChanged();
                      })
                    }
                  >
                    Use this text
                  </Btn>
                  <span className="ml-2 text-[11px] text-ink-subtle">At least 200 characters.</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </Card>
  );
}
