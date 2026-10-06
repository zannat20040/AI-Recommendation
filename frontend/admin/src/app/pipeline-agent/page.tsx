"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { api, type PipelineAgentRunSummary, type UniversitySummary } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { IconActivity, IconSearch } from "@/components/icons";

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

// Runs the agent for however many universities are checked -- one as
// easily as all of them in one go. Each selected university still gets
// its own lock/stage sequence inside the one triggered run (see
// app.services.pipeline_agent's own module docstring) -- this is one run
// covering N universities, not N separate runs.
function TriggerPanel({ onTriggered }: { onTriggered: (runId: string) => void }) {
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(null);
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [triggering, setTriggering] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listUniversities()
      .then((rows) => setUniversities(rows))
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)));
  }, []);

  const filtered = useMemo(() => {
    if (!universities) return [];
    const q = search.trim().toLowerCase();
    if (!q) return universities;
    return universities.filter(
      (u) =>
        u.university_name.toLowerCase().includes(q) ||
        u.master_university_id.toLowerCase().includes(q),
    );
  }, [universities, search]);

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function runNow() {
    const ids = [...selected];
    const names = universities?.filter((u) => ids.includes(u.master_university_id)) ?? [];
    confirmAction({
      title: "Run the pipeline agent?",
      description: `This will autonomously sync from the CRM, research missing course data from the web, scrape, publish, and clean up old data for ${ids.length} universit${ids.length === 1 ? "y" : "ies"} (${names.map((u) => u.university_name).join(", ")}) -- all automatically, with no further confirmation at any step. You'll be able to review exactly what it did afterward.`,
      confirmLabel: `Run agent (${ids.length})`,
      destructive: false,
      onConfirm: async () => {
        setTriggering(true);
        setError(null);
        try {
          const { run_id } = await api.runPipelineAgent(ids);
          onTriggered(run_id);
        } catch (exc) {
          setError(exc instanceof Error ? exc.message : String(exc));
        } finally {
          setTriggering(false);
        }
      },
    });
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      <div className="py-4 px-5 border-b border-[#EEF0F5]">
        <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
          Run the agent
        </div>
        <div className="mt-1 text-[12.5px] text-ink-faint">
          Pick one or more universities -- they all run in this one triggered run, each
          going through its own sync/research/scrape/publish/cleanup sequence.
        </div>
      </div>

      <div className="p-5 flex flex-col gap-3">
        <div className="relative max-w-sm">
          <IconSearch className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-ink-faint" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search universities…"
            className="w-full h-9.5 pl-9 pr-3 rounded-[7px] border border-line font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring"
          />
        </div>

        {universities === null ? (
          <p className="text-[12.5px] text-ink-muted">Loading universities…</p>
        ) : (
          <div className="max-h-64 overflow-y-auto border border-[#EEF0F5] rounded-lg divide-y divide-[#F2F4F8]">
            {filtered.length === 0 ? (
              <p className="p-3 text-[12.5px] text-ink-muted">No matches.</p>
            ) : (
              filtered.map((u) => (
                <label
                  key={u.master_university_id}
                  className="flex items-center gap-2.5 py-2 px-3 text-[12.5px] cursor-pointer hover:bg-hover-subtle"
                >
                  <input
                    type="checkbox"
                    checked={selected.has(u.master_university_id)}
                    onChange={() => toggle(u.master_university_id)}
                    className="h-3.5 w-3.5 accent-primary"
                  />
                  <span className="font-semibold text-ink-strong">{u.university_name}</span>
                  <span className="font-mono text-[11px] text-ink-faint">
                    {u.master_university_id}
                  </span>
                </label>
              ))
            )}
          </div>
        )}

        {error && (
          <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3 text-[12.5px] font-semibold text-status-red-tint">
            {error}
          </div>
        )}

        <div className="flex items-center gap-3">
          <button
            type="button"
            disabled={selected.size === 0 || triggering}
            onClick={runNow}
            className={`inline-flex items-center gap-1.5 h-9.5 px-4 rounded-[7px] border border-transparent bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#17356E] ${
              selected.size === 0 || triggering ? "opacity-50" : "opacity-100"
            }`}
          >
            {triggering && (
              <span className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-current/30 border-t-current" />
            )}
            Run agent{selected.size > 0 ? ` (${selected.size})` : ""}
          </button>
          {selected.size > 0 && (
            <button
              type="button"
              onClick={() => setSelected(new Set())}
              className="text-[12px] font-semibold text-ink-muted hover:text-ink-strong"
            >
              Clear selection
            </button>
          )}
        </div>
      </div>
    </section>
  );
}

export default function PipelineAgentListPage() {
  const router = useRouter();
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
          research, scrape, publish, and cleanup. Run it for one university or several
          at once below, or open a past run to see exactly what it did.
        </p>
      </div>

      <TriggerPanel onTriggered={(runId) => router.push(`/pipeline-agent/${runId}`)} />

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
            <p className="text-[13px] text-ink-muted">No agent runs yet.</p>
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
