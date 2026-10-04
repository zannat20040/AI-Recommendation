"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  api,
  type PipelineAgentRunDetail,
  type PipelineAgentUniversityRun,
} from "@/lib/api";
import { IconArrowLeft, IconChevronDown } from "@/components/icons";
import { useBreadcrumb } from "@/components/TopBar";

const POLL_MS = 4_000;

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

const STATUS_STYLE: Record<string, string> = {
  running: "bg-health-amber/12 text-status-amber border-[#F2D08A]",
  done: "bg-status-green-bg text-status-green border-[#BFE3D3]",
  failed: "bg-status-red-bg text-status-red-tint border-status-red-line",
  skipped_locked: "bg-surface-subtle text-ink-muted border-line",
  ok: "bg-status-green-bg text-status-green border-[#BFE3D3]",
  skipped: "bg-surface-subtle text-ink-muted border-line",
  error: "bg-status-red-bg text-status-red-tint border-status-red-line",
};

function StatusBadge({ status }: { status: string }) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${STATUS_STYLE[status] ?? "bg-surface-subtle text-ink-muted border-line"}`}
    >
      {status.replace(/_/g, " ")}
    </span>
  );
}

function UniversityCard({
  run,
  detail,
  expanded,
  onToggle,
}: {
  run: PipelineAgentUniversityRun;
  detail: PipelineAgentRunDetail;
  expanded: boolean;
  onToggle: () => void;
}) {
  const stageLog = detail.stage_log.filter((s) => s.master_university_id === run.master_university_id);
  const fieldLog = detail.field_research_log.filter(
    (f) => f.master_university_id === run.master_university_id,
  );

  return (
    <div className="border border-line rounded-xl overflow-hidden bg-white">
      <button
        type="button"
        onClick={onToggle}
        className="w-full flex items-center gap-3 py-3.5 px-5 text-left hover:bg-hover-subtle"
      >
        <StatusBadge status={run.status} />
        <Link
          href={`/universities/${run.master_university_id}`}
          onClick={(e) => e.stopPropagation()}
          className="font-mono text-[12.5px] text-primary hover:underline"
        >
          {run.master_university_id}
        </Link>
        {run.summary && (
          <div className="flex-1 flex flex-wrap gap-x-4 gap-y-1 text-[11.5px] text-ink-muted">
            {Object.entries(run.summary).map(([k, v]) => (
              <span key={k}>
                <span className="text-ink-faint">{k.replace(/_/g, " ")}:</span>{" "}
                <span className="font-semibold text-ink">{String(v)}</span>
              </span>
            ))}
          </div>
        )}
        {run.error && (
          <span className="flex-1 text-[11.5px] text-status-red-tint truncate">{run.error}</span>
        )}
        <IconChevronDown
          className={`h-3.5 w-3.5 flex-none text-ink-faint transition-transform ${expanded ? "rotate-180" : ""}`}
        />
      </button>

      {expanded && (
        <div className="border-t border-[#EEF0F5] p-5 flex flex-col gap-5">
          <div>
            <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-faint mb-2">
              Stage log
            </div>
            {stageLog.length === 0 ? (
              <p className="text-[12.5px] text-ink-muted">Nothing logged yet.</p>
            ) : (
              <div className="flex flex-col gap-1.5">
                {stageLog.map((s) => (
                  <div key={s.id} className="flex items-start gap-2.5 text-[12.5px]">
                    <StatusBadge status={s.outcome} />
                    <span className="font-semibold text-ink-strong w-24 flex-none">{s.stage}</span>
                    <span className="text-ink-muted break-all">
                      {Object.keys(s.detail).length > 0 ? JSON.stringify(s.detail) : "—"}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div>
            <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-ink-faint mb-2">
              Field research ({fieldLog.length})
            </div>
            {fieldLog.length === 0 ? (
              <p className="text-[12.5px] text-ink-muted">No fields were researched this run.</p>
            ) : (
              <div className="flex flex-col gap-2">
                {fieldLog.map((f) => (
                  <div key={f.id} className="text-[12.5px] border border-[#EEF0F5] rounded-lg p-2.5">
                    <div className="flex items-center gap-2">
                      <StatusBadge status={f.outcome === "filled" ? "ok" : "skipped"} />
                      <span className="font-mono font-semibold text-ink-strong">{f.field_path}</span>
                      {f.confidence != null && (
                        <span className="text-ink-faint">confidence: {f.confidence.toFixed(2)}</span>
                      )}
                    </div>
                    {f.outcome === "filled" && (
                      <div className="mt-1.5 flex flex-col gap-0.5 text-ink-muted">
                        <div>
                          value: <span className="font-semibold text-ink">{String(f.value_json)}</span>
                        </div>
                        {f.evidence && <div>evidence: &ldquo;{f.evidence}&rdquo;</div>}
                        {f.source_url && (
                          <a
                            href={f.source_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-primary hover:underline break-all"
                          >
                            {f.source_url}
                          </a>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function PipelineAgentRunDetailPage() {
  const params = useParams<{ runId: string }>();
  const runId = params.runId;
  const { setCrumb } = useBreadcrumb();
  const [detail, setDetail] = useState<PipelineAgentRunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    setCrumb(runId);
  }, [runId, setCrumb]);

  useEffect(() => {
    let cancelled = false;

    function refresh() {
      api
        .getPipelineAgentRun(runId)
        .then((d) => {
          if (cancelled) return;
          setDetail(d);
          if (d.status !== "running" && pollRef.current) {
            clearInterval(pollRef.current);
            pollRef.current = null;
          }
        })
        .catch((exc) => {
          if (!cancelled) setError(exc instanceof Error ? exc.message : String(exc));
        });
    }

    refresh();
    pollRef.current = setInterval(refresh, POLL_MS);
    return () => {
      cancelled = true;
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [runId]);

  return (
    <div className="w-full max-w-7xl mx-auto pt-[clamp(20px,3vw,34px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5">
      <Link
        href="/pipeline-agent"
        className="inline-flex items-center gap-1.5 text-[12.5px] font-semibold text-ink-muted hover:text-ink-strong"
      >
        <IconArrowLeft className="h-3.5 w-3.5" />
        All runs
      </Link>

      {error && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
          {error}
        </div>
      )}

      {detail === null ? (
        <p className="text-[13px] text-ink-muted">Loading…</p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <StatusBadge status={detail.status} />
            <h1 className="font-display text-[20px] font-bold tracking-[-0.02em] text-ink-strong">
              Run {detail.run_id}
            </h1>
            {detail.status === "running" && (
              <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current text-status-amber" />
            )}
          </div>
          <p className="text-[12.5px] text-ink-muted">
            Started {formatDateTime(detail.started_at)}
            {detail.finished_at && <> · finished {formatDateTime(detail.finished_at)}</>}
          </p>
          {detail.error && (
            <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
              {detail.error}
            </div>
          )}

          <div className="flex flex-col gap-3">
            {detail.universities.map((run) => (
              <UniversityCard
                key={run.master_university_id}
                run={run}
                detail={detail}
                expanded={expanded === run.master_university_id}
                onToggle={() =>
                  setExpanded(expanded === run.master_university_id ? null : run.master_university_id)
                }
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
