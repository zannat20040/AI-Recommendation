"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type IntakePeriod, type UniversityRunStatus } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { Btn, Card, Pill } from "@/components/courses/ui";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const ACTIVE = ["queued", "running"];
const label = (p: { month: number; year: number }) => `${MONTHS[p.month - 1]} ${p.year}`;

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof Error ? err.message : "Request failed";
}

function stateText(s: UniversityRunStatus): { text: string; tone: "muted" | "green" | "amber" | "red" } {
  if (!s.run_id) return { text: "not refreshed yet", tone: "muted" };
  if (ACTIVE.includes(s.run_status ?? "")) return { text: "refreshing…", tone: "amber" };
  if (s.run_status === "paused") return { text: "paused", tone: "amber" };
  if (s.run_status === "completed_with_errors") return { text: "finished, some pages stuck", tone: "red" };
  if (s.run_status === "completed") return { text: "finished", tone: "green" };
  return { text: s.run_status ?? "", tone: "muted" };
}

export default function IntakesPage() {
  const [periods, setPeriods] = useState<IntakePeriod[]>([]);
  const [selected, setSelected] = useState<IntakePeriod | null>(null);
  const [rows, setRows] = useState<UniversityRunStatus[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api.listIntakePeriods().then(setPeriods).catch((e) => toast.error(message(e))).finally(() => setLoading(false));
  }, []);

  const loadStatus = useCallback(async (p: IntakePeriod) => {
    setRows(await api.intakePeriodStatus(p.month, p.year));
  }, []);

  useEffect(() => {
    if (!selected) return;
    void loadStatus(selected).catch((e) => toast.error(message(e)));
  }, [selected, loadStatus]);

  const running = rows.some((r) => ACTIVE.includes(r.run_status ?? ""));
  useEffect(() => {
    if (!selected || !running) return;
    const t = setInterval(() => void loadStatus(selected).catch(() => undefined), 5000);
    return () => clearInterval(t);
  }, [selected, running, loadStatus]);

  const start = (p: IntakePeriod) =>
    confirmAction({
      title: `Refresh ${label(p)}?`,
      description: `Re-reads the ${p.intakes} ${label(p)} intake(s) of ${p.courses} course(s) in ${p.universities} universit${p.universities === 1 ? "y" : "ies"} from their official pages. Only changed pages are read by the AI; changed data is turned into PDFs and staged. Nothing goes live until you publish each university.`,
      confirmLabel: "Refresh",
      destructive: false,
      onConfirm: () =>
        void (async () => {
          setBusy(true);
          try {
            const results = await api.refreshIntakePeriod(p.month, p.year);
            const started = results.filter((r) => r.outcome === "started").length;
            const skipped = results.filter((r) => r.outcome !== "started");
            toast.success(`${started} universit${started === 1 ? "y" : "ies"} started.`);
            skipped.forEach((r) => toast.error(`${r.university_name}: ${r.outcome === "already_running" ? "a run is already going, wait for it" : r.detail ?? r.outcome}`));
            setSelected(p);
            await loadStatus(p);
          } catch (e) {
            toast.error(message(e));
          } finally {
            setBusy(false);
          }
        })(),
    });

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-6">
      <div>
        <h1 className="text-xl font-semibold text-ink-strong">Intakes</h1>
        <p className="text-xs text-ink-muted">
          Pick an intake period to re-check all its courses in every university. Unchanged pages are skipped; changed ones are re-read, turned into PDFs and staged for publishing.
        </p>
      </div>

      <Card title="Intake periods">
        {loading ? (
          <p className="text-sm text-ink-muted">Loading…</p>
        ) : periods.length === 0 ? (
          <p className="text-sm text-ink-muted">No active intakes yet. Create courses first.</p>
        ) : (
          <ul className="divide-y divide-line">
            {periods.map((p) => (
              <li key={`${p.year}-${p.month}`} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <button type="button" className="text-left" onClick={() => setSelected(p)}>
                  <span className="block text-sm font-semibold text-ink-strong">{label(p)}</span>
                  <span className="text-xs text-ink-muted">
                    {p.universities} universit{p.universities === 1 ? "y" : "ies"} · {p.courses} courses · {p.intakes} intakes
                  </span>
                </button>
                <div className="flex items-center gap-2">
                  {selected?.month === p.month && selected.year === p.year && <Pill tone="green">selected</Pill>}
                  <Btn onClick={() => setSelected(p)}>View</Btn>
                  <Btn tone="primary" disabled={busy} onClick={() => start(p)}>Refresh all</Btn>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {selected && (
        <Card title={`${label(selected)}: universities`}>
          <ul className="divide-y divide-line">
            {rows.map((r) => {
              const st = stateText(r);
              return (
                <li key={r.master_university_id} className="py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <Link href={`/universities/${encodeURIComponent(r.master_university_id)}/courses`} className="text-sm font-semibold text-ink-strong hover:underline">
                        {r.university_name}
                      </Link>
                      <p className="text-xs text-ink-muted">
                        {r.intakes} intake(s)
                        {Object.keys(r.counts).length > 0 && " · " + Object.entries(r.counts).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ")}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <Pill tone={st.tone}>{st.text}</Pill>
                      {r.staged_chunks > 0 && (
                        <Link href={`/universities/${encodeURIComponent(r.master_university_id)}`} className="text-xs font-semibold text-status-amber hover:underline">
                          {r.staged_chunks} staged: publish
                        </Link>
                      )}
                    </div>
                  </div>
                  {r.problems.length > 0 && (
                    <ul className="mt-2 space-y-1 rounded-badge border border-line p-2">
                      {r.problems.map((pr) => (
                        <li key={pr.url} className="text-xs">
                          <a href={pr.url} target="_blank" rel="noreferrer" className="break-all underline text-ink">{pr.url}</a>
                          <span className="ml-2 text-status-red">
                            {pr.state === "needs_paste" ? "Could not be read" : "Skipped"}
                            {pr.error_detail ? `: ${pr.error_detail}` : pr.error_class ? `: ${pr.error_class}` : ""}
                          </span>
                          {pr.state === "needs_paste" && <span className="ml-2 text-ink-muted">Paste its text on the courses page.</span>}
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      )}
    </div>
  );
}
