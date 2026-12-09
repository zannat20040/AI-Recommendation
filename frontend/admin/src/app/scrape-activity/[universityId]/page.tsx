"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type ScrapeRun, type StageEvent } from "@/lib/api";
import { formatRelativeTime } from "@/lib/formatRelativeTime";
import { useBreadcrumb } from "@/components/TopBar";
import { IconActivity, IconArrowLeft, IconRefresh } from "@/components/icons";
import { PAGE_CONTAINER, PAGE_TITLE } from "@/lib/ui";
import { EmptyBlock } from "@/components/EmptyBlock";
import { SkeletonList, SkeletonCard } from "@/components/skeletons/Skeleton";

// Live + historical view over scrape_run_log (app/services/scrape_progress.py)
// -- built 2026-10 after a real production report that scraping had gone
// slow for a specific university with no way to see WHERE the time went
// short of SSH/container log access. Polls while any run is still
// 'running' (auto-stops once the newest run settles), and shows the full
// per-stage duration breakdown for every past run too, so a run that
// already finished slowly can still be diagnosed after the fact.
const POLL_INTERVAL_MS = 4000;

function errorMessage(exc: unknown): string {
  return exc instanceof ApiError ? exc.message : exc instanceof Error ? exc.message : String(exc);
}

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return `${minutes}m ${rest}s`;
}

function statusPillClasses(status: string): string {
  if (status === "running") return "text-status-amber bg-health-amber/10";
  if (status === "failed") return "text-status-red bg-status-red-bg";
  return "text-status-green bg-status-green-bg";
}

function slowestStage(stages: StageEvent[]): string | null {
  if (stages.length === 0) return null;
  return stages.reduce((a, b) => (b.duration_seconds > a.duration_seconds ? b : a)).stage;
}

export default function ScrapeActivityPage() {
  const params = useParams<{ universityId: string }>();
  const universityId = params.universityId;
  const { setCrumb } = useBreadcrumb();

  const [universityName, setUniversityName] = useState<string | null>(null);
  const [runs, setRuns] = useState<ScrapeRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  async function refresh() {
    try {
      const list = await api.getScrapeRuns(universityId);
      setRuns(list);
    } catch (exc) {
      toast.error(`Couldn't load scrape activity: ${errorMessage(exc)}`);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    api
      .getUniversity(universityId)
      .then((detail) => {
        setUniversityName(detail.metadata.university_name);
        setCrumb(detail.metadata.university_name);
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps -- universityId only, runs once per route; crumb resets on pathname change via BreadcrumbProvider itself
  }, [universityId]);

  // Auto-poll only while the newest run is still 'running' -- stops on its
  // own the moment that run settles, same "don't poll forever" shape as
  // pollTask.ts's bounded polling, just list-shaped instead of single-task.
  useEffect(() => {
    const stillRunning = runs.some((run) => run.status === "running");
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
    if (stillRunning) {
      pollRef.current = setInterval(() => {
        setNow(Date.now());
        void refresh();
      }, POLL_INTERVAL_MS);
    }
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- re-arms only on runs' own running/not-running transition
  }, [runs.map((r) => r.status).join(",")]);

  return (
    <div className={PAGE_CONTAINER}>
      <div>
      <Link
        href={`/universities/${universityId}`}
        className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink-muted hover:text-ink no-underline mb-4"
      >
        <IconArrowLeft className="h-3.5 w-3.5" />
        Back to university
      </Link>

      <div className="flex items-center gap-2.5 mb-1">
        <IconActivity className="h-5 w-5 text-primary" />
        <h1 className={PAGE_TITLE}>
          Scrape activity
        </h1>
      </div>
      <p className="text-[13px] text-ink-faint mb-6">
        {universityName ?? universityId} — live progress for a running scrape, and a per-stage
        timing breakdown for every past run.
      </p>

      <div className="flex items-center justify-between mb-3">
        <span className="text-[12.5px] text-ink-faint">
          {runs.length} run{runs.length === 1 ? "" : "s"}
        </span>
        <button
          type="button"
          onClick={() => void refresh()}
          className="inline-flex items-center gap-1.5 h-8 px-3 rounded-md text-[12.5px] font-semibold border border-line bg-surface hover:bg-hover-subtle"
        >
          <IconRefresh className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {loading ? (
        <SkeletonCard title={false}>
          <SkeletonList />
        </SkeletonCard>
      ) : runs.length === 0 ? (
        <div className="bg-white border border-line rounded-xl">
          <EmptyBlock title="No scrape runs recorded for this university yet" />
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {runs.map((run) => {
            const slow = slowestStage(run.stages);
            return (
              <div
                key={run.task_id}
                className="bg-white border border-line rounded-xl p-4"
              >
                <div className="flex flex-wrap items-center gap-2.5 mb-2">
                  <span
                    className={`inline-flex items-center gap-1.25 text-[11px] font-semibold whitespace-nowrap rounded-full py-0.75 px-2.25 ${statusPillClasses(
                      run.status,
                    )}`}
                  >
                    {run.status.charAt(0).toUpperCase() + run.status.slice(1)}
                  </span>
                  <span className="text-[12px] text-ink-muted">
                    {run.scrape_type === "selective" ? "Selective scrape" : "Full scrape"}
                  </span>
                  <span className="text-[12px] text-ink-faint">
                    started {formatRelativeTime(new Date(run.started_at).getTime(), now)}
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle ml-auto">
                    {run.task_id.slice(0, 8)}
                  </span>
                </div>

                {run.status === "running" && run.current_stages.length > 0 && (
                  <div className="mb-2 flex flex-col gap-0.5">
                    {run.current_stages.map((stage) => {
                      const elapsed = Math.max(
                        0,
                        Math.round((now - new Date(stage.started_at).getTime()) / 1000),
                      );
                      return (
                        <div
                          key={stage.stage}
                          className="text-[12.5px] text-status-amber font-semibold"
                        >
                          On: {stage.label} — running {formatDuration(elapsed)}
                        </div>
                      );
                    })}
                  </div>
                )}
                {run.status === "failed" && run.error && (
                  <div className="mb-2 text-[12.5px] text-status-red">{run.error}</div>
                )}

                {run.stages.length > 0 && (
                  <div className="flex flex-col gap-1 mt-2">
                    {run.stages.map((stage) => (
                      <div
                        key={stage.stage}
                        className="flex items-center gap-2 text-[12.5px] py-1 px-2 rounded-md bg-surface"
                      >
                        <span
                          className={`flex-1 ${stage.stage === slow ? "font-semibold text-status-amber" : "text-ink-muted"}`}
                        >
                          {stage.label}
                          {stage.stage === slow && run.stages.length > 1 ? " (slowest)" : ""}
                        </span>
                        <span className="font-mono text-ink-subtle">
                          {formatDuration(stage.duration_seconds)}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {run.status === "success" && run.finished_at && (
                  <div className="mt-2 text-[12px] text-ink-faint">
                    finished in{" "}
                    {formatDuration(
                      (new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()) /
                        1000,
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
      </div>
    </div>
  );
}
