"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, periodLabel, type IntakePeriod, type UniversityReview, type UniversityRunStatus } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { Btn, Card, Page, PageHeader, Pill, inputCls } from "@/components/courses/ui";
import { Pager } from "@/components/courses/Pager";
import { ReviewList } from "@/components/courses/ReviewList";
import { SkeletonBlock } from "@/components/skeletons/Skeleton";

const ACTIVE = ["queued", "running"];
const UNIVERSITIES_PER_PAGE = 8;
const PAGES_SHOWN = 5;

type Tone = "muted" | "green" | "amber" | "red";
type Group = "refreshing" | "attention" | "finished" | "notstarted";
type Kind = "all" | "month" | "term";

const GROUP_LABEL: Record<Group, string> = {
  refreshing: "Refreshing",
  attention: "Needs attention",
  finished: "Finished",
  notstarted: "Not started",
};

function message(err: unknown): string {
  return err instanceof ApiError || err instanceof Error ? err.message : "Request failed";
}

function groupOf(s: UniversityRunStatus): Group {
  if (!s.run_id) return "notstarted";
  if (ACTIVE.includes(s.run_status ?? "")) return "refreshing";
  if (s.run_status === "paused" || s.run_status === "completed_with_errors" || s.run_status === "failed") return "attention";
  return "finished";
}

function stateText(s: UniversityRunStatus): { text: string; tone: Tone } {
  switch (s.run_status) {
    case undefined:
    case null:
      return { text: "not refreshed yet", tone: "muted" };
    case "queued":
    case "running":
      return { text: "refreshing…", tone: "amber" };
    case "paused":
      return { text: "paused, resumes by itself", tone: "amber" };
    case "completed_with_errors":
      return { text: "finished, some pages stuck", tone: "red" };
    case "completed":
      return { text: "finished", tone: "green" };
    default:
      return { text: s.run_status.replace("_", " "), tone: "muted" };
  }
}

const sameKey = (a: IntakePeriod, b: IntakePeriod) => a.year === b.year && (a.month ?? null) === (b.month ?? null) && (a.term ?? null) === (b.term ?? null);
const keyOf = (p: IntakePeriod) => `${p.year}-${p.month ?? ""}-${p.term ?? ""}`;

function PagesList({ pages }: { pages: UniversityRunStatus["pages"] }) {
  const [all, setAll] = useState(false);
  const shown = all ? pages : pages.slice(0, PAGES_SHOWN);
  return (
    <ul className="mt-2 space-y-1 rounded-badge border border-line p-2">
      {shown.map((pg) => (
        <li key={pg.url} className="text-xs">
          <a href={pg.url} target="_blank" rel="noreferrer" className="break-all text-ink underline">{pg.url}</a>
          <span className={`ml-2 ${pg.state === "done" ? (pg.outcome.startsWith("re-read: ") && !pg.outcome.includes("nothing new") ? "font-semibold text-status-green" : "text-ink-muted") : "text-status-red"}`}>
            {pg.outcome}
          </span>
        </li>
      ))}
      {pages.length > PAGES_SHOWN && (
        <li>
          <button type="button" className="text-xs font-semibold text-ink-nav hover:underline" onClick={() => setAll(!all)}>
            {all ? "Show fewer pages" : `Show all ${pages.length} pages`}
          </button>
        </li>
      )}
    </ul>
  );
}

export default function IntakesPage() {
  const [periods, setPeriods] = useState<IntakePeriod[]>([]);
  const [selected, setSelected] = useState<IntakePeriod | null>(null);
  const [rows, setRows] = useState<UniversityRunStatus[]>([]);
  const [reviews, setReviews] = useState<UniversityReview[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [periodQuery, setPeriodQuery] = useState("");
  const [kind, setKind] = useState<Kind>("all");
  const [uniQuery, setUniQuery] = useState("");
  const [group, setGroup] = useState<Group | "all">("all");
  const [uniPage, setUniPage] = useState(0);
  const [openPages, setOpenPages] = useState<Set<string>>(new Set());

  useEffect(() => {
    api.listIntakePeriods().then(setPeriods).catch((e) => toast.error(message(e))).finally(() => setLoading(false));
  }, []);

  const loadStatus = useCallback(async (p: IntakePeriod) => {
    const [status, review] = await Promise.all([api.intakePeriodStatus(p), api.intakePeriodReview(p)]);
    setRows(status);
    setReviews(review);
  }, []);

  useEffect(() => {
    if (!selected) return;
    setUniPage(0);
    setGroup("all");
    setUniQuery("");
    setOpenPages(new Set());
    void loadStatus(selected).catch((e) => toast.error(message(e)));
  }, [selected, loadStatus]);

  const running = rows.some((r) => ACTIVE.includes(r.run_status ?? ""));
  useEffect(() => {
    if (!selected || !running) return;
    const t = setInterval(() => void loadStatus(selected).catch(() => undefined), 5000);
    return () => clearInterval(t);
  }, [selected, running, loadStatus]);

  useEffect(() => setUniPage(0), [uniQuery, group]);

  const visiblePeriods = useMemo(
    () =>
      periods.filter((p) => {
        if (kind === "month" && !p.month) return false;
        if (kind === "term" && !p.term) return false;
        return periodLabel(p).toLowerCase().includes(periodQuery.trim().toLowerCase());
      }),
    [periods, kind, periodQuery],
  );
  const byYear = useMemo(() => {
    const map = new Map<number, IntakePeriod[]>();
    visiblePeriods.forEach((p) => map.set(p.year, [...(map.get(p.year) ?? []), p]));
    return [...map.entries()].sort((a, b) => a[0] - b[0]);
  }, [visiblePeriods]);

  const counts = useMemo(() => {
    const c: Record<Group, number> = { refreshing: 0, attention: 0, finished: 0, notstarted: 0 };
    rows.forEach((r) => (c[groupOf(r)] += 1));
    return c;
  }, [rows]);
  const filteredRows = useMemo(
    () =>
      rows.filter(
        (r) =>
          r.university_name.toLowerCase().includes(uniQuery.trim().toLowerCase()) && (group === "all" || groupOf(r) === group),
      ),
    [rows, uniQuery, group],
  );
  const pageRows = filteredRows.slice(uniPage * UNIVERSITIES_PER_PAGE, (uniPage + 1) * UNIVERSITIES_PER_PAGE);

  const start = (p: IntakePeriod) =>
    confirmAction({
      title: `Update ${periodLabel(p)}?`,
      description: `Updates ${p.universities} universit${p.universities === 1 ? "y" : "ies"} with a ${periodLabel(p)} intake: looks for new pages, reads course, fees, scholarship, accommodation and admission pages, and stages the result. If it stops, it carries on by itself. Nothing goes live until you review and publish.`,
      confirmLabel: "Update",
      destructive: false,
      onConfirm: () =>
        void (async () => {
          setBusy(true);
          try {
            const results = await api.refreshIntakePeriod(p);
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

  const chip = (active: boolean) =>
    `rounded-badge border px-2.5 py-1 text-xs font-semibold ${active ? "border-ink-nav bg-ink-nav/10 text-ink-strong" : "border-line text-ink-muted hover:text-ink"}`;

  return (
    <Page>
      <PageHeader
        title="Intakes"
        subtitle="Pick an intake period (a month or a term), update every university in it with one click, then review and publish."
      />

      <Card title={`1. Choose an intake period${periods.length ? ` (${periods.length})` : ""}`}>
        {loading ? (
          <div className="flex flex-col gap-3">
            {Array.from({ length: 3 }).map((_, i) => (
              <SkeletonBlock key={i} className="h-12 w-full" />
            ))}
          </div>
        ) : periods.length === 0 ? (
          <p className="text-sm text-ink-muted">No active intakes yet. Create courses first.</p>
        ) : (
          <>
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <input className={`${inputCls} max-w-xs`} placeholder="Search, e.g. Fall or October 2027" value={periodQuery} onChange={(e) => setPeriodQuery(e.target.value)} />
              {(["all", "month", "term"] as const).map((k) => (
                <button key={k} type="button" className={chip(kind === k)} onClick={() => setKind(k)}>
                  {k === "all" ? "All" : k === "month" ? "Months" : "Terms"}
                </button>
              ))}
            </div>
            {byYear.length === 0 && <p className="text-sm text-ink-muted">No period matches.</p>}
            <div className="space-y-3">
              {byYear.map(([year, list], index) => (
                <details key={year} open={index < 2 || periodQuery !== "" || (selected?.year === year)} className="rounded-badge border border-line">
                  <summary className="cursor-pointer select-none px-3 py-2 text-sm font-semibold text-ink-strong">
                    {year} <span className="ml-1 text-xs font-normal text-ink-muted">({list.length} period{list.length === 1 ? "" : "s"})</span>
                  </summary>
                  <ul className="divide-y divide-line border-t border-line px-3">
                    {list.map((p) => {
                      const isSelected = selected !== null && sameKey(selected, p);
                      return (
                        <li key={keyOf(p)} className={`flex flex-wrap items-center justify-between gap-2 py-2.5 ${isSelected ? "bg-ink-nav/5" : ""}`}>
                          <button type="button" className="text-left" onClick={() => setSelected(p)}>
                            <span className="block text-sm font-semibold text-ink-strong">
                              {periodLabel(p)} <span className="text-[11px] font-normal text-ink-muted">{p.term ? "term" : "month"}</span>
                            </span>
                            <span className="text-xs text-ink-muted">
                              {p.universities} universit{p.universities === 1 ? "y" : "ies"} · {p.courses} courses · {p.intakes} intakes
                            </span>
                          </button>
                          <div className="flex items-center gap-2">
                            {isSelected && <Pill tone="green">selected</Pill>}
                            <Btn onClick={() => setSelected(p)}>View</Btn>
                            <Btn tone="primary" disabled={busy} onClick={() => start(p)}>Update all</Btn>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </details>
              ))}
            </div>
          </>
        )}
      </Card>

      {selected && (
        <Card title={`2. ${periodLabel(selected)}: ${rows.length} universit${rows.length === 1 ? "y" : "ies"}`}>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <button type="button" className={chip(group === "all")} onClick={() => setGroup("all")}>All ({rows.length})</button>
            {(Object.keys(GROUP_LABEL) as Group[]).map((g) => (
              <button key={g} type="button" className={chip(group === g)} onClick={() => setGroup(g)}>
                {GROUP_LABEL[g]} ({counts[g]})
              </button>
            ))}
            <input className={`${inputCls} ml-auto max-w-xs`} placeholder="Search a university" value={uniQuery} onChange={(e) => setUniQuery(e.target.value)} />
          </div>
          {filteredRows.length === 0 && <p className="text-sm text-ink-muted">No university matches.</p>}
          <ul className="divide-y divide-line">
            {pageRows.map((r) => {
              const st = stateText(r);
              const opened = openPages.has(r.master_university_id);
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
                      {r.pages.length > 0 && (
                        <Btn
                          onClick={() =>
                            setOpenPages((prev) => {
                              const next = new Set(prev);
                              if (next.has(r.master_university_id)) next.delete(r.master_university_id);
                              else next.add(r.master_university_id);
                              return next;
                            })
                          }
                        >
                          {opened ? "Hide pages" : `Pages (${r.pages.length})`}
                        </Btn>
                      )}
                    </div>
                  </div>
                  {opened && r.pages.length > 0 && <PagesList pages={r.pages} />}
                </li>
              );
            })}
          </ul>
          <Pager page={uniPage} total={filteredRows.length} perPage={UNIVERSITIES_PER_PAGE} onPage={setUniPage} />
        </Card>
      )}

      {selected && reviews.length > 0 && <ReviewList rows={reviews} />}
    </Page>
  );
}
