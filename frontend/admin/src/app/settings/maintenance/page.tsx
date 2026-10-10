"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError, type EmbeddingMigrationReport } from "@/lib/api";
import { EmbeddingMigrationReportSchema } from "@/lib/api/embeddingMigration";
import { confirmAction } from "@/lib/confirmAction";
import { pollTaskUntilTerminal } from "@/lib/pollTask";

// 10 min ceiling (300 * 2s) -- generous for the real ~1600-row volume this
// migration processes today; see embedding_migration.py's own docstring for
// why this exists at all (2026-10 Pinecone embedding-quota incident).
const EMBEDDING_MIGRATION_MAX_POLL_ATTEMPTS = 300;

type Progress = { stage: string; done: number; total: number };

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
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    abortRef.current = controller;
    return () => controller.abort();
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
              progress: { stage: p.stage, done: p.done, total: p.total },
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

  const running = state.kind === "running";

  return (
    <div className="mx-auto max-w-2xl p-6">
      <h1 className="text-lg font-semibold text-ink">Maintenance</h1>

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
              </>
            ) : (
              <p>Starting…</p>
            )}
            <p className="mt-2 text-[11px] text-ink-muted/70">Task: {state.taskId}</p>
          </div>
        )}

        {state.kind === "success" && (
          <div className="mt-4 rounded-card border border-brand/30 bg-brand/10 p-3 text-xs text-brand-tint">
            <p className="font-semibold">Done.</p>
            <p>
              University chunks: {state.report.university_chunks_migrated}/
              {state.report.university_chunks_total} · Alumni: {state.report.alumni_migrated}/
              {state.report.alumni_total} · Approved recommendations:{" "}
              {state.report.approved_corpus_migrated}/{state.report.approved_corpus_total}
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
