"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, type PipelineAgentRunSummary } from "@/lib/api";
import { IconActivity } from "@/components/icons";

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString([], {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

const STATUS_STYLE: Record<PipelineAgentRunSummary["status"], string> = {
  running: "bg-health-amber/12 text-status-amber border-[#F2D08A]",
  done: "bg-status-green-bg text-status-green border-[#BFE3D3]",
  failed: "bg-status-red-bg text-status-red-tint border-status-red-line",
};

export default function PipelineAgentListPage() {
  const [runs, setRuns] = useState<PipelineAgentRunSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listPipelineAgentRuns()
      .then((rows) => setRuns(rows))
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)));
  }, []);

  return (
    <div className="w-full max-w-7xl mx-auto pt-[clamp(20px,3vw,34px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5">
      <div>
        <h1 className="font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
          Pipeline Agent
        </h1>
        <p className="mt-1.5 max-w-[65ch] text-[13.5px] text-ink-muted">
          Every autonomous, zero-checkpoint run -- CRM sync, mapping, missing-field
          research, scrape, publish, and cleanup -- triggered from a university page.
          Open a run to see exactly what it did.
        </p>
      </div>

      {error && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
          {error}
        </div>
      )}

      <section className="bg-white border border-line rounded-xl overflow-hidden">
        {runs === null ? (
          <p className="p-5 text-[13px] text-ink-muted">Loading…</p>
        ) : runs.length === 0 ? (
          <div className="p-8 flex flex-col items-center gap-2 text-center">
            <IconActivity className="h-6 w-6 text-ink-faint" />
            <p className="text-[13px] text-ink-muted">
              No agent runs yet -- trigger one from any university&apos;s page.
            </p>
          </div>
        ) : (
          <div className="flex flex-col">
            {runs.map((run, i) => (
              <Link
                key={run.run_id}
                href={`/pipeline-agent/${run.run_id}`}
                className={`flex items-center gap-3 py-3.5 px-5 hover:bg-hover-subtle ${
                  i < runs.length - 1 ? "border-b border-[#F2F4F8]" : ""
                }`}
              >
                <span
                  className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${STATUS_STYLE[run.status]}`}
                >
                  {run.status}
                </span>
                <div className="flex-1 min-w-0">
                  <div className="text-[13px] font-semibold text-ink-strong truncate">
                    {run.target_university_ids.length} university
                    {run.target_university_ids.length === 1 ? "" : "ies"}:{" "}
                    <span className="font-mono text-[12px] text-ink-muted">
                      {run.target_university_ids.join(", ")}
                    </span>
                  </div>
                  {run.error && (
                    <div className="mt-0.5 text-[11.5px] text-status-red-tint truncate">
                      {run.error}
                    </div>
                  )}
                </div>
                <div className="flex-none text-[11.5px] text-ink-faint whitespace-nowrap">
                  {formatDateTime(run.started_at)}
                </div>
              </Link>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
