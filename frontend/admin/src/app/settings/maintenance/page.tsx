"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError, type EmbeddingMigrationReport } from "@/lib/api";
import { EmbeddingMigrationReportSchema, type ServerResources } from "@/lib/api/embeddingMigration";
import { confirmAction } from "@/lib/confirmAction";
import { pollTaskUntilTerminal } from "@/lib/pollTask";

// Rough real requirement for self-hosting intfloat/multilingual-e5-large
// (the model Pinecone's own hosted inference used before the 2026-10
// quota incident) in-process instead of calling out to a vendor: ~2.2GB
// of model weights plus runtime overhead to actually run inference, and
// ~2.5GB of disk for the weights themselves. Deliberately a bit above the
// bare minimum -- this server already runs Postgres/Redis/backend/
// celery-worker/nginx/two frontends side by side, so "available" needs
// real margin, not a number that works only if nothing else is using
// memory at that moment.
const SELF_HOST_MIN_AVAILABLE_MEMORY_GB = 3;
const SELF_HOST_MIN_FREE_DISK_GB = 2.5;

// 3 hour ceiling (5400 * 2s), matching worker.py's own
// MIGRATION_HARD_DEADLINE_SECONDS -- raised from an original 10 min
// (2026-10, same day): the real production chunk total (~21,500) needs
// far longer than first estimated, and the old 10-min ceiling kept
// showing "taking longer than expected" for a run that was still
// genuinely, healthily working -- confusing, not actually informative.
// The task itself survives a closed tab/refresh regardless (GET
// /embedding-migration/current resumes watching it) -- this constant
// only controls how long THIS poll loop keeps watching before giving up
// and showing the "still running in the background" message.
const EMBEDDING_MIGRATION_MAX_POLL_ATTEMPTS = 5400;

type Progress = { stage: string; done: number; total: number; skipped: number };

type RunState =
  | { kind: "idle" }
  | { kind: "running"; taskId: string; progress: Progress | null }
  | { kind: "success"; report: EmbeddingMigrationReport }
  | { kind: "failure"; error: string }
  | { kind: "timeout"; taskId: string };

const STAGE_LABELS: Record<string, string> = {
  university_chunks: "University chunks",
  alumni: "Alumni stories",
  approved_corpus: "Approved recommendations",
};

export default function MaintenancePage() {
  const [state, setState] = useState<RunState>({ kind: "idle" });
  const [force, setForce] = useState(false);
  const [resources, setResources] = useState<ServerResources | "error" | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    abortRef.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    api
      .getServerResources()
      .then(setResources)
      .catch(() => setResources("error"));
  }, []);

  // On mount, ask the server (Redis-backed, not localStorage) whether a
  // run is already in progress -- without this, refreshing the page (or
  // opening it from a different tab/device) silently loses track of a
  // run that's still genuinely going, showing "idle" with no indication
  // anything is happening even though it's actively working server-side.
  useEffect(() => {
    api
      .getCurrentEmbeddingMigration()
      .then(({ task_id }) => {
        if (task_id) void watchTask(task_id);
      })
      .catch(() => undefined); // best-effort -- worst case, just shows idle
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function watchTask(taskId: string) {
    setState({ kind: "running", taskId, progress: null });
    try {
      const outcome = await pollTaskUntilTerminal(
        taskId,
        EMBEDDING_MIGRATION_MAX_POLL_ATTEMPTS,
        abortRef.current?.signal,
        (status) => {
          const p = status.progress;
          if (
            p &&
            typeof p.stage === "string" &&
            typeof p.done === "number" &&
            typeof p.total === "number"
          ) {
            setState({
              kind: "running",
              taskId,
              progress: {
                stage: p.stage,
                done: p.done,
                total: p.total,
                skipped: typeof p.skipped === "number" ? p.skipped : 0,
              },
            });
          }
        },
      );
      if (outcome.kind === "aborted") return;
      if (outcome.kind === "success") {
        setState({ kind: "success", report: EmbeddingMigrationReportSchema.parse(outcome.result) });
      } else if (outcome.kind === "failure") {
        setState({ kind: "failure", error: outcome.error });
      } else {
        setState({ kind: "timeout", taskId });
      }
    } catch (exc) {
      setState({
        kind: "failure",
        error: exc instanceof ApiError ? exc.message : "Lost track of the running migration.",
      });
    }
  }

  async function runMigration() {
    try {
      const { task_id } = await api.runEmbeddingMigration(force);
      await watchTask(task_id);
    } catch (exc) {
      setState({
        kind: "failure",
        error: exc instanceof ApiError ? exc.message : "Could not start the migration.",
      });
    }
  }

  const [cancelling, setCancelling] = useState(false);

  async function cancelMigration() {
    setCancelling(true);
    try {
      abortRef.current?.abort(); // stop this tab's own poll loop immediately
      await api.cancelEmbeddingMigration();
      abortRef.current = new AbortController(); // fresh signal for the next run
      setState({ kind: "idle" });
    } catch (exc) {
      setState({
        kind: "failure",
        error: exc instanceof ApiError ? exc.message : "Could not cancel the migration.",
      });
    } finally {
      setCancelling(false);
    }
  }

  const running = state.kind === "running";

  return (
    <div className="mx-auto max-w-2xl p-6">
      <h1 className="text-lg font-semibold text-ink">Maintenance</h1>

      <div className="mt-6 rounded-card border border-line bg-surface p-5">
        <h2 className="text-sm font-semibold text-ink">Server Resources</h2>
        <p className="mt-2 text-sm text-ink-muted">
          Live RAM/disk headroom on the same container the embedding migration (and Celery
          worker) runs in — answers whether self-hosting an embedding model locally, instead of
          calling out to a vendor, would actually fit here.
        </p>
        {resources === null && <p className="mt-3 text-xs text-ink-muted">Checking…</p>}
        {resources === "error" && (
          <p className="mt-3 text-xs text-status-red-tint">Could not read server resources.</p>
        )}
        {resources !== null && resources !== "error" && (
          <div className="mt-3 text-xs text-ink-muted">
            {resources.memory_available_gb !== null ? (
              <p>
                Memory available: <strong>{resources.memory_available_gb} GB</strong> of{" "}
                {resources.memory_total_gb} GB total
              </p>
            ) : (
              <p>Memory info isn&rsquo;t available on this host (e.g. running outside Linux).</p>
            )}
            <p>
              Disk free: <strong>{resources.disk_free_gb} GB</strong> of {resources.disk_total_gb}{" "}
              GB total
            </p>
            {resources.memory_available_gb !== null && (
              <p className="mt-2 font-medium text-ink">
                {resources.memory_available_gb >= SELF_HOST_MIN_AVAILABLE_MEMORY_GB &&
                resources.disk_free_gb >= SELF_HOST_MIN_FREE_DISK_GB
                  ? `✓ Likely fits a self-hosted embedding model (needs roughly ${SELF_HOST_MIN_AVAILABLE_MEMORY_GB}GB RAM + ${SELF_HOST_MIN_FREE_DISK_GB}GB disk).`
                  : `✗ Likely too tight for a self-hosted embedding model right now (needs roughly ${SELF_HOST_MIN_AVAILABLE_MEMORY_GB}GB RAM + ${SELF_HOST_MIN_FREE_DISK_GB}GB disk free).`}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="mt-6 rounded-card border border-line bg-surface p-5">
        <h2 className="text-sm font-semibold text-ink">Re-embed All Vectors</h2>
        <p className="mt-2 text-sm text-ink-muted">
          Re-embeds university chunks, alumni stories, and approved-recommendation text through
          Gemini and re-stores them in Pinecone. By default this skips anything already confirmed
          on Gemini, so re-running after a partial/failed run only redoes what&rsquo;s still
          missing — it won&rsquo;t re-spend Gemini calls on rows that already succeeded. This can
          take a few minutes; leave this page open or come back later and check the Activity log.
        </p>

        <label className="mt-4 flex items-center gap-2 text-xs text-ink-muted">
          <input
            type="checkbox"
            checked={force}
            onChange={(e) => setForce(e.target.checked)}
            disabled={running}
            className="h-3.5 w-3.5"
          />
          Force: re-process everything, even rows already migrated
        </label>

        <button
          type="button"
          disabled={running}
          onClick={() =>
            confirmAction({
              title: force ? "Re-process everything, even already-migrated rows?" : "Run the embedding migration?",
              description: force
                ? "This ignores what's already been migrated and re-embeds every eligible row again — real Gemini quota, normally only needed if you suspect the tracking itself is wrong."
                : "This only processes rows not yet confirmed on Gemini (new, failed, or still on the old Pinecone model). Safe to run as often as needed.",
              confirmLabel: "Run migration",
              destructive: force,
              onConfirm: () => void runMigration(),
            })
          }
          className="mt-4 rounded-badge border border-line bg-surface-subtle px-3 py-1.5 text-xs font-medium text-ink outline-none hover:bg-line/40 focus-visible:ring-2 focus-visible:ring-primary disabled:cursor-not-allowed disabled:opacity-50"
        >
          {running ? "Running…" : "Run Embedding Migration"}
        </button>

        {state.kind === "running" && (
          <div className="mt-4 rounded-card border border-line bg-surface-subtle p-3 text-xs text-ink-muted">
            {state.progress ? (
              <>
                <div className="flex justify-between">
                  <span>{STAGE_LABELS[state.progress.stage] ?? state.progress.stage}</span>
                  <span>
                    {state.progress.done}/{state.progress.total}
                    {state.progress.skipped > 0 && ` · ${state.progress.skipped} skipped`}
                  </span>
                </div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-line">
                  <div
                    className="h-full rounded-full bg-brand transition-all"
                    style={{
                      width: `${
                        state.progress.total > 0
                          ? Math.min(100, (state.progress.done / state.progress.total) * 100)
                          : 100
                      }%`,
                    }}
                  />
                </div>
                {state.progress.skipped > 0 && (
                  <p className="mt-1 text-[11px] text-ink-muted/70">
                    {state.progress.skipped} already migrated — skipped, not re-processed
                  </p>
                )}
              </>
            ) : (
              <p>Starting…</p>
            )}
            <p className="mt-2 text-[11px] text-ink-muted/70">Task: {state.taskId}</p>
          </div>
        )}

        {(state.kind === "running" || state.kind === "timeout") && (
          <button
            type="button"
            disabled={cancelling}
            onClick={() =>
              confirmAction({
                title: "Cancel this migration?",
                description:
                  "Clears the run so a fresh one can start immediately. If the current run is genuinely wedged (not just slow), this is the only way to recover without server access — any rows it already finished stay migrated, nothing is undone.",
                confirmLabel: "Cancel migration",
                destructive: true,
                onConfirm: () => void cancelMigration(),
              })
            }
            className="mt-3 rounded-badge border border-status-red/30 px-3 py-1.5 text-xs font-medium text-status-red-tint outline-none hover:bg-status-red/10 focus-visible:ring-2 focus-visible:ring-primary disabled:cursor-not-allowed disabled:opacity-50"
          >
            {cancelling ? "Cancelling…" : "Cancel / Force-stop"}
          </button>
        )}

        {state.kind === "success" && (
          <div className="mt-4 rounded-card border border-brand/30 bg-brand/10 p-3 text-xs text-brand-tint">
            <p className="font-semibold">Done.</p>
            <p>
              University chunks: {state.report.university_chunks_migrated}/
              {state.report.university_chunks_total}
              {state.report.university_chunks_skipped > 0 &&
                ` (+${state.report.university_chunks_skipped} skipped)`}{" "}
              · Alumni: {state.report.alumni_migrated}/{state.report.alumni_total}
              {state.report.alumni_skipped > 0 && ` (+${state.report.alumni_skipped} skipped)`}{" "}
              · Approved recommendations: {state.report.approved_corpus_migrated}/
              {state.report.approved_corpus_total}
              {state.report.approved_corpus_skipped > 0 &&
                ` (+${state.report.approved_corpus_skipped} skipped)`}
            </p>
            {state.report.errors.length > 0 && (
              <ul className="mt-2 list-inside list-disc">
                {state.report.errors.map((err, i) => (
                  <li key={i}>{err}</li>
                ))}
              </ul>
            )}
          </div>
        )}
        {state.kind === "failure" && (
          <p className="mt-4 rounded-card border border-status-red/30 bg-status-red/10 p-3 text-xs text-status-red-tint">
            {state.error}
          </p>
        )}
        {state.kind === "timeout" && (
          <p className="mt-4 rounded-card border border-line bg-surface-subtle p-3 text-xs text-ink-muted">
            This is taking longer than expected — it may still finish in the background. Check
            the Activity log for the result (task: {state.taskId}).
          </p>
        )}
      </div>
    </div>
  );
}
