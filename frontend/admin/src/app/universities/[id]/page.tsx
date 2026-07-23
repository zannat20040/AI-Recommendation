"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type DiscoveredLink,
  type PdfRow,
  type SectionCandidate,
  type StagedDelta,
  type StaleWhitelistedLink,
  type UniversityDetail,
  type UniversityMetadata,
  type WhitelistUrlRow,
} from "@/lib/api";
import { CountPill, StatusBadge } from "@/components/StatusBadge";

export default function UniversityDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const [detail, setDetail] = useState<UniversityDetail | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [gone, setGone] = useState(false);
  // per-source scrape selection: whitelist url ids + pdf section ids
  const [selectedUrlIds, setSelectedUrlIds] = useState<Set<number>>(new Set());
  const [selectedSectionIds, setSelectedSectionIds] = useState<Set<number>>(new Set());
  const selectedCount = selectedUrlIds.size + selectedSectionIds.size;

  function toggleIn(set: Set<number>, id: number): Set<number> {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  }

  const refresh = useCallback(async () => {
    try {
      setDetail(await api.getUniversity(id));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    }
  }, [id]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function run(
    label: string,
    action: () => Promise<unknown>,
    options?: { confirmText?: string; removesEntity?: boolean },
  ) {
    if (options?.confirmText && !window.confirm(options.confirmText)) return;
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await action();
      setMessage(`${label} — ${summarize(result)}`);
      if (options?.removesEntity) {
        setGone(true);
      } else {
        await refresh();
      }
    } catch (exc) {
      setError(`${label} failed: ${exc instanceof Error ? exc.message : String(exc)}`);
    } finally {
      setBusy(false);
    }
  }

  if (gone) {
    return (
      <div className="space-y-3">
        <div className="rounded-card border border-status-green-line bg-status-green-bg px-4 py-2 text-sm text-status-green">
          {message ?? "Entity deleted."}
        </div>
        <Link href="/" className="text-sm text-brand hover:text-primary">
          ← Back to universities
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <Link href="/" className="text-sm text-brand hover:text-primary">
        ← Universities
      </Link>

      {detail && (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="font-display text-xl font-semibold text-primary">
              {detail.metadata.university_name}
            </h1>
            <div className="font-mono text-xs text-ink-muted">{id}</div>
            {detail.metadata.country && (
              <div className="text-xs text-ink-muted">{detail.metadata.country}</div>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            {selectedCount > 0 && (
              <Action
                label={`Scrape selected (${selectedCount})`}
                busy={busy}
                onClick={() =>
                  run("Selective scrape enqueued", async () => {
                    const result = await api.scrape(id, {
                      url_ids: [...selectedUrlIds],
                      section_ids: [...selectedSectionIds],
                    });
                    setSelectedUrlIds(new Set());
                    setSelectedSectionIds(new Set());
                    return result;
                  })
                }
              />
            )}
            <Action label="Re-scrape all" busy={busy} onClick={() => run("Scrape enqueued", () => api.scrape(id))} />
            <Action label="Run Cutover" busy={busy} onClick={() => run("Cutover enqueued", () => api.cutover(id))} />
            <Action
              label="Purge retired"
              destructive
              busy={busy}
              onClick={() =>
                run("Purge", () => api.purge(id), {
                  confirmText:
                    "Hard-delete all retired content (flagged/superseded chunks, removed sources)? This cannot be undone.",
                })
              }
            />
            <Action
              label="Delete Entity"
              destructive
              busy={busy}
              onClick={() =>
                run("Delete entity", () => api.deleteUniversity(id), {
                  confirmText:
                    "Delete this university entirely — vectors first, then every row? This cannot be undone.",
                  removesEntity: true,
                })
              }
            />
          </div>
        </div>
      )}

      {message && (
        <div className="rounded-card border border-status-green-line bg-status-green-bg px-4 py-2 text-sm text-status-green">
          {message}
        </div>
      )}
      {error && (
        <div className="rounded-card border border-status-red-line bg-status-red-bg px-4 py-2 text-sm text-status-red">
          {error}
        </div>
      )}

      {detail === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : (
        <>
          <RequirementsCard id={id} metadata={detail.metadata} busy={busy} run={run} />
          <ChunksCard detail={detail} />
          <DeltaCard id={id} delta={detail.newest_delta} busy={busy} run={run} />
          <LinksCard
            id={id}
            whitelist={detail.whitelist}
            busy={busy}
            run={run}
            selected={selectedUrlIds}
            onToggle={(urlId) => setSelectedUrlIds((prev) => toggleIn(prev, urlId))}
          />
          <PdfsCard
            id={id}
            pdfs={detail.pdfs}
            busy={busy}
            run={run}
            selected={selectedSectionIds}
            onToggle={(sectionId) =>
              setSelectedSectionIds((prev) => toggleIn(prev, sectionId))
            }
          />
        </>
      )}
    </div>
  );
}

type RunFn = (
  label: string,
  action: () => Promise<unknown>,
  options?: { confirmText?: string },
) => Promise<void>;

function summarize(result: unknown): string {
  if (result !== null && typeof result === "object") {
    const r = result as Record<string, unknown>;
    if ("task_id" in r) return `task ${String(r.task_id)}`;
    if ("success" in r) {
      const counts = Object.entries(r)
        .filter(([k, v]) => typeof v === "number" && v !== 0 && k !== "id")
        .map(([k, v]) => `${k.replaceAll("_", " ")}: ${String(v)}`)
        .join(", ");
      return r.success === true ? `done (${counts || "nothing to do"})` : `FAILED: ${String(r.error ?? "")}`;
    }
  }
  return "done";
}

function Card({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-card border border-line bg-surface p-4">
      <h2 className="mb-3 text-base font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Action({
  label,
  onClick,
  busy,
  destructive,
}: {
  label: string;
  onClick: () => void;
  busy?: boolean;
  destructive?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={busy}
      className={`rounded-badge border px-3 py-1.5 text-sm font-medium disabled:opacity-50 ${
        destructive
          ? "border-status-red-line text-status-red hover:bg-status-red-bg"
          : "border-line bg-surface text-ink hover:bg-surface-subtle"
      }`}
    >
      {label}
    </button>
  );
}

const NUMERIC_REQUIREMENT_FIELDS = [
  { key: "min_ielts_required", label: "Min IELTS", step: 0.5, min: 0, max: 9 },
  { key: "min_pte_required", label: "Min PTE", step: 1, min: 10, max: 90 },
  {
    key: "min_ielts_equivalent_required",
    label: "Min IELTS-equivalent (internal test)",
    step: 1,
    min: 0,
    max: 9,
  },
  { key: "min_cgpa_required", label: "Min CGPA", step: 0.01, min: 0.01, max: 100 },
  { key: "max_study_gap_years", label: "Max study gap (years)", step: 1, min: 0, max: 20 },
  {
    key: "average_tuition_fee_annual_gbp",
    label: "Avg tuition fee (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
  {
    key: "average_living_cost_annual_gbp",
    label: "Avg living cost (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
] as const;

const TRI_STATE_REQUIREMENT_FIELDS = [
  { key: "moi_allowed", label: "MOI letter accepted" },
  { key: "ielts_equivalent_allowed", label: "IELTS-equivalent tests accepted" },
  { key: "scholarship_available", label: "Scholarship available" },
] as const;

const ARRAY_REQUIREMENT_FIELDS = [
  { key: "available_intakes", label: "Available intakes" },
  { key: "available_degrees", label: "Available degrees" },
] as const;

function triStateToInput(value: boolean | null): string {
  if (value === true) return "true";
  if (value === false) return "false";
  return "";
}

function RequirementsCard({
  id,
  metadata,
  busy,
  run,
}: {
  id: string;
  metadata: UniversityMetadata;
  busy: boolean;
  run: RunFn;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [metadataKey, setMetadataKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  // Reset from the server's current values whenever they actually change (a
  // successful save bumps last_updated) — not on every render, so in-progress
  // edits aren't clobbered, matching DeltaCard's deltaKey pattern.
  useEffect(() => {
    if (metadata.last_updated !== metadataKey) {
      setMetadataKey(metadata.last_updated);
      setValues({
        min_ielts_required: metadata.min_ielts_required?.toString() ?? "",
        min_pte_required: metadata.min_pte_required?.toString() ?? "",
        min_ielts_equivalent_required: metadata.min_ielts_equivalent_required?.toString() ?? "",
        min_cgpa_required: metadata.min_cgpa_required?.toString() ?? "",
        max_study_gap_years: metadata.max_study_gap_years?.toString() ?? "",
        moi_allowed: triStateToInput(metadata.moi_allowed),
        ielts_equivalent_allowed: triStateToInput(metadata.ielts_equivalent_allowed),
        scholarship_available: triStateToInput(metadata.scholarship_available),
        average_tuition_fee_annual_gbp: metadata.average_tuition_fee_annual_gbp?.toString() ?? "",
        average_living_cost_annual_gbp: metadata.average_living_cost_annual_gbp?.toString() ?? "",
        available_intakes: metadata.available_intakes?.join(", ") ?? "",
        available_degrees: metadata.available_degrees?.join(", ") ?? "",
      });
      setTouched(new Set());
      setFormError(null);
    }
  }, [metadata, metadataKey]);

  function markTouched(key: string, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
    setTouched((prev) => new Set(prev).add(key));
  }

  function buildPatch(): Record<string, number | boolean | string[] | null> | null {
    const patch: Record<string, number | boolean | string[] | null> = {};
    for (const field of NUMERIC_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      if (raw === "") {
        patch[field.key] = null;
        continue;
      }
      const parsed = Number(raw);
      if (Number.isNaN(parsed)) {
        setFormError(`${field.label} must be a number, or blank to clear it.`);
        return null;
      }
      patch[field.key] = parsed;
    }
    for (const field of TRI_STATE_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key];
      patch[field.key] = raw === "" ? null : raw === "true";
    }
    for (const field of ARRAY_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      patch[field.key] =
        raw === ""
          ? null
          : raw
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
    }
    return patch;
  }

  return (
    <Card title="Admission requirements & costs">
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4">
        {NUMERIC_REQUIREMENT_FIELDS.map((field) => {
          const currentlyUnverified = metadata[field.key] === null;
          return (
            <label key={field.key} className="flex flex-col gap-1 text-sm">
              <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <input
                type="number"
                step={field.step}
                min={field.min}
                max={field.max}
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified"
                className="rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
              />
              {currentlyUnverified && !touched.has(field.key) && (
                <StatusBadge tone="amber">Not yet verified</StatusBadge>
              )}
            </label>
          );
        })}
        {TRI_STATE_REQUIREMENT_FIELDS.map((field) => {
          const currentlyUnverified = metadata[field.key] === null;
          return (
            <label key={field.key} className="flex flex-col gap-1 text-sm">
              <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
                {field.label}
              </span>
              <select
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                className="rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
              >
                <option value="">Not yet verified</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
              {currentlyUnverified && !touched.has(field.key) && (
                <StatusBadge tone="amber">Not yet verified</StatusBadge>
              )}
            </label>
          );
        })}
      </div>
      {ARRAY_REQUIREMENT_FIELDS.map((field) => {
        const currentlyUnverified = metadata[field.key] === null;
        return (
          <label key={field.key} className="mt-3 flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
              {field.label}
            </span>
            <input
              type="text"
              value={values[field.key] ?? ""}
              onChange={(e) => markTouched(field.key, e.target.value)}
              placeholder="Not yet verified (comma-separated)"
              className="rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
            />
            {currentlyUnverified && !touched.has(field.key) && (
              <StatusBadge tone="amber">Not yet verified</StatusBadge>
            )}
          </label>
        );
      })}
      {formError && <p className="mt-3 text-sm text-status-red">{formError}</p>}
      <div className="mt-3 flex items-center gap-2">
        <button
          type="button"
          disabled={busy || touched.size === 0}
          onClick={() => {
            setFormError(null);
            const patch = buildPatch();
            if (patch === null) return;
            void run("Save requirements", () => api.updateRequirements(id, patch));
          }}
          className="rounded-badge bg-primary px-3 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
        >
          Save changes{touched.size > 0 ? ` (${touched.size})` : ""}
        </button>
        <span className="text-xs text-ink-muted">
          manual correction — recorded distinctly from scrape-confirmed values, but counts as
          confirmed either way
        </span>
      </div>
    </Card>
  );
}

function ChunksCard({ detail }: { detail: UniversityDetail }) {
  const c = detail.chunks;
  return (
    <Card title="Chunks">
      <div className="flex flex-wrap gap-2">
        <CountPill label="staging (awaiting cutover)" count={c.staging} tone="amber" />
        <CountPill label="live" count={c.scraped} tone="green" />
        <CountPill label="flagged (awaiting purge)" count={c.flagged} tone="red" />
        <CountPill label="superseded (awaiting purge)" count={c.superseded} tone="amber" />
        <CountPill label="orphaned (no vector)" count={c.orphaned} tone="red" />
        <CountPill
          label="purge retry pending (pinecone delete failed)"
          count={c.purge_failed}
          tone="red"
        />
        {c.staging + c.scraped + c.flagged + c.superseded + c.orphaned === 0 && (
          <span className="text-sm text-ink-muted">No chunks yet — run a scrape.</span>
        )}
      </div>
    </Card>
  );
}

function DeltaCard({
  id,
  delta,
  busy,
  run,
}: {
  id: string;
  delta: StagedDelta | null;
  busy: boolean;
  run: RunFn;
}) {
  // per-field review state, reset whenever a different delta arrives
  const [accepted, setAccepted] = useState<Set<string>>(new Set());
  const [values, setValues] = useState<Record<string, string>>({});
  const [deltaKey, setDeltaKey] = useState<number | null>(null);

  useEffect(() => {
    if (delta && delta.id !== deltaKey) {
      setDeltaKey(delta.id);
      setAccepted(new Set(Object.keys(delta.proposed_changes)));
      setValues(
        Object.fromEntries(
          Object.entries(delta.proposed_changes).map(([field, change]) => [
            field,
            String(change.proposed),
          ]),
        ),
      );
    }
  }, [delta, deltaKey]);

  if (delta === null) {
    return (
      <Card title="Metadata delta">
        <p className="text-sm text-ink-muted">No staged delta.</p>
      </Card>
    );
  }

  const pending = !delta.error && !delta.applied_at;
  const fields = Object.entries(delta.proposed_changes);
  const edited = fields.some(
    ([field, change]) =>
      accepted.has(field) && values[field] !== String(change.proposed),
  );
  const rejectedCount = fields.length - accepted.size;
  const state = delta.error
    ? { badge: <StatusBadge tone="red">check failed</StatusBadge>, note: delta.error }
    : delta.applied_at
      ? { badge: <StatusBadge tone="green">applied</StatusBadge>, note: `went live ${delta.applied_at}` }
      : {
          badge: <StatusBadge tone="amber">pending review</StatusBadge>,
          note: "accept, edit or reject each field, save the review, then Run Cutover",
        };

  return (
    <Card title={`Metadata delta #${delta.id}`}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-sm">
        {state.badge}
        <span className="text-ink-muted">{state.note}</span>
      </div>
      {delta.model_used && (
        <p className="mb-2 font-mono text-xs text-ink-muted">source: {delta.model_used}</p>
      )}
      {fields.length > 0 && (
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-ink-muted">
            <tr>
              {pending && <th className="py-1 pr-2" title="include in cutover" />}
              <th className="py-1 pr-3">Field</th>
              <th className="py-1 pr-3">Current</th>
              <th className="py-1">Proposed</th>
            </tr>
          </thead>
          <tbody>
            {fields.map(([field, change]) => {
              const isAccepted = accepted.has(field);
              return (
                <tr key={field} className={`border-t border-line ${isAccepted ? "" : "opacity-50"}`}>
                  {pending && (
                    <td className="py-1 pr-2">
                      <input
                        type="checkbox"
                        aria-label={`include ${field} in cutover`}
                        checked={isAccepted}
                        onChange={() =>
                          setAccepted((prev) => {
                            const next = new Set(prev);
                            if (next.has(field)) next.delete(field);
                            else next.add(field);
                            return next;
                          })
                        }
                      />
                    </td>
                  )}
                  <td className="py-1 pr-3 font-mono text-xs">
                    {field}
                    {!isAccepted && pending && (
                      <span className="ml-2">
                        <StatusBadge tone="red">rejected</StatusBadge>
                      </span>
                    )}
                  </td>
                  <td className="py-1 pr-3">{String(change.current)}</td>
                  <td className="py-1 font-medium">
                    {pending ? (
                      <input
                        value={values[field] ?? ""}
                        disabled={!isAccepted}
                        aria-label={`proposed value for ${field}`}
                        onChange={(e) =>
                          setValues((prev) => ({ ...prev, [field]: e.target.value }))
                        }
                        className="w-40 rounded-badge border border-line bg-surface px-2 py-0.5 text-sm disabled:opacity-60"
                      />
                    ) : (
                      String(change.proposed)
                    )}
                    {pending && isAccepted && values[field] !== String(change.proposed) && (
                      <span className="ml-2">
                        <StatusBadge tone="amber">edited</StatusBadge>
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {pending && fields.length > 0 && (
        <div className="mt-3 flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void run(
                "Save delta review",
                () =>
                  api.reviewDelta(
                    id,
                    delta.id,
                    Object.fromEntries(
                      fields
                        .filter(([field]) => accepted.has(field))
                        .map(([field]) => [field, values[field]]),
                    ),
                  ),
                rejectedCount === fields.length
                  ? { confirmText: "Reject every proposed field? The next cutover will apply no metadata changes." }
                  : undefined,
              )
            }
            className="rounded-badge bg-primary px-3 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
          >
            Save review ({accepted.size} accepted{rejectedCount ? `, ${rejectedCount} rejected` : ""}
            {edited ? ", edited" : ""})
          </button>
          <span className="text-xs text-ink-muted">
            saving stores a reviewed copy — the original #{delta.id} stays for audit
          </span>
        </div>
      )}
    </Card>
  );
}

function LinksCard({
  id,
  whitelist,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  whitelist: WhitelistUrlRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<number>;
  onToggle: (urlId: number) => void;
}) {
  return (
    <Card title="Whitelisted links">
      {whitelist.length === 0 ? (
        <p className="text-sm text-ink-muted">No links yet — discover some below.</p>
      ) : (
        <table className="mb-4 w-full text-left text-sm">
          <thead className="text-xs uppercase text-ink-muted">
            <tr>
              <th className="py-1 pr-2" title="select for scrape" />
              <th className="py-1 pr-3">URL</th>
              <th className="py-1 pr-3">Status</th>
              <th className="py-1">Actions</th>
            </tr>
          </thead>
          <tbody>
            {whitelist.map((row) => (
              <tr key={row.id} className="border-t border-line align-top">
                <td className="py-1.5 pr-2">
                  {row.status === "active" && (
                    <input
                      type="checkbox"
                      aria-label={`select ${row.url} for scrape`}
                      checked={selected.has(row.id)}
                      onChange={() => onToggle(row.id)}
                    />
                  )}
                </td>
                <td className="max-w-md break-all py-1.5 pr-3 font-mono text-xs">
                  {row.url}
                  {row.last_scrape_error && (
                    <div className="mt-0.5 text-xs text-status-red">
                      last scrape failed: {row.last_scrape_error}
                    </div>
                  )}
                </td>
                <td className="py-1.5 pr-3">
                  <StatusBadge status={row.status} />
                </td>
                <td className="py-1.5">
                  {row.status === "active" ? (
                    <Action
                      label="Remove"
                      destructive
                      busy={busy}
                      onClick={() =>
                        run(
                          "Remove link",
                          () => api.removeUrl(id, row.id),
                          {
                            confirmText:
                              "Remove this link? Its live chunks are flagged immediately and staged chunks are retired (restorable, not deleted).",
                          },
                        )
                      }
                    />
                  ) : (
                    <Action
                      label="Restore"
                      busy={busy}
                      onClick={() => run("Restore link", () => api.restoreUrl(id, row.id))}
                    />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <DiscoverPanel id={id} busy={busy} run={run} />
    </Card>
  );
}

function DiscoverPanel({
  id,
  busy,
  run,
}: {
  id: string;
  busy: boolean;
  run: RunFn;
}) {
  const [siteUrl, setSiteUrl] = useState("");
  const [keywords, setKeywords] = useState("");
  const [candidates, setCandidates] = useState<DiscoveredLink[] | null>(null);
  const [stale, setStale] = useState<StaleWhitelistedLink[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState<string | null>(null);

  async function discover() {
    setDiscovering(true);
    setDiscoverError(null);
    setCandidates(null);
    setStale([]);
    setSelected(new Set());
    try {
      const result = await api.discoverLinks(id, siteUrl, keywords.trim() || null);
      setCandidates(result.links);
      setStale(result.stale_whitelisted);
    } catch (exc) {
      setDiscoverError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setDiscovering(false);
    }
  }

  function toggle(url: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(url)) next.delete(url);
      else next.add(url);
      return next;
    });
  }

  return (
    <div className="rounded-card border border-line bg-surface-subtle p-3">
      <h3 className="mb-2 text-sm font-semibold">Discover / sync links</h3>
      <div className="mb-2 flex flex-wrap gap-2">
        <input
          value={siteUrl}
          onChange={(e) => setSiteUrl(e.target.value)}
          placeholder="https://university.ac.uk"
          className="w-72 rounded-badge border border-line bg-surface px-2 py-1 text-sm"
        />
        <input
          value={keywords}
          onChange={(e) => setKeywords(e.target.value)}
          placeholder="keywords, comma-separated (max 5)"
          className="w-72 rounded-badge border border-line bg-surface px-2 py-1 text-sm"
        />
        <button
          type="button"
          onClick={() => void discover()}
          disabled={discovering || siteUrl.trim() === ""}
          className="rounded-badge bg-primary px-3 py-1 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
        >
          {discovering ? "Discovering…" : "Discover"}
        </button>
      </div>
      {discoverError && (
        <p className="mb-2 text-sm text-status-red">{discoverError}</p>
      )}
      {stale.length > 0 && (
        <div className="mb-3 rounded-card border border-status-red-line bg-status-red-bg p-3">
          <h4 className="mb-1 text-sm font-semibold text-status-red">
            Stale whitelisted links — direct probe confirmed they are gone
          </h4>
          <ul className="space-y-1">
            {stale.map((link) => (
              <li key={link.id} className="flex items-center gap-2 text-sm">
                <StatusBadge tone="red">{link.reason}</StatusBadge>
                <span className="break-all font-mono text-xs">{link.url}</span>
                <Action
                  label="Remove"
                  destructive
                  busy={busy}
                  onClick={() =>
                    void run(
                      "Remove stale link",
                      async () => {
                        const result = await api.removeUrl(id, link.id);
                        setStale((prev) => prev.filter((s) => s.id !== link.id));
                        return result;
                      },
                      {
                        confirmText:
                          "Remove this stale link? Its live chunks are flagged immediately (restorable, not deleted).",
                      },
                    )
                  }
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      {candidates && (
        <>
          <ul className="mb-2 max-h-72 space-y-1 overflow-y-auto">
            {candidates.map((link) => (
              <li key={link.normalized_url} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={selected.has(link.url)}
                  disabled={link.already_whitelisted}
                  onChange={() => toggle(link.url)}
                />
                <span className="break-all font-mono text-xs">{link.url}</span>
                {link.suggested_data_type && (
                  <StatusBadge tone="amber">{link.suggested_data_type}</StatusBadge>
                )}
                {link.already_whitelisted && (
                  <StatusBadge tone="green">whitelisted</StatusBadge>
                )}
              </li>
            ))}
          </ul>
          <button
            type="button"
            disabled={busy || selected.size === 0}
            onClick={() =>
              void run("Add links", async () => {
                const result = await api.addWhitelistUrls(id, [...selected]);
                setCandidates(null);
                setSelected(new Set());
                return result;
              })
            }
            className="rounded-badge bg-primary px-3 py-1 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
          >
            Add {selected.size} selected to whitelist
          </button>
        </>
      )}
    </div>
  );
}

function SectionReviewPanel({
  id,
  pdfId,
  busy,
  run,
}: {
  id: string;
  pdfId: string;
  busy: boolean;
  run: RunFn;
}) {
  const [candidates, setCandidates] = useState<SectionCandidate[] | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);

  async function review() {
    setLoading(true);
    setReviewError(null);
    setCandidates(null);
    setChosen(new Set());
    try {
      const { sections } = await api.listSections(id, pdfId);
      setCandidates(sections);
    } catch (exc) {
      setReviewError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }

  function toggle(index: number) {
    setChosen((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  return (
    <div className="mb-3 rounded-card border border-line bg-surface-subtle p-3">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void review()}
          disabled={loading || busy}
          className="rounded-badge bg-primary px-3 py-1 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
        >
          {loading ? "Splitting…" : "Review sections"}
        </button>
        <span className="text-xs text-ink-muted">
          heading-split candidates — pick the ones worth scraping
        </span>
      </div>
      {reviewError && <p className="mt-2 text-sm text-status-red">{reviewError}</p>}
      {candidates && candidates.length === 0 && (
        <p className="mt-2 text-sm text-ink-muted">No sections found in this PDF.</p>
      )}
      {candidates && candidates.length > 0 && (
        <>
          <ul className="mt-2 mb-2 max-h-72 space-y-1 overflow-y-auto">
            {candidates.map((section) => (
              <li
                key={section.section_index}
                className="flex items-center gap-2 text-sm"
              >
                <input
                  type="checkbox"
                  aria-label={`select section ${section.section_index}`}
                  checked={chosen.has(section.section_index)}
                  disabled={section.already_selected}
                  onChange={() => toggle(section.section_index)}
                />
                <span className="font-medium">
                  {section.heading ?? <em>preamble</em>}
                </span>
                <span className="text-xs text-ink-muted">
                  {section.char_count.toLocaleString()} chars
                </span>
                {section.suggested_data_type && (
                  <StatusBadge tone="amber">{section.suggested_data_type}</StatusBadge>
                )}
                {section.already_selected && (
                  <StatusBadge tone="green">selected</StatusBadge>
                )}
              </li>
            ))}
          </ul>
          <button
            type="button"
            disabled={busy || chosen.size === 0}
            onClick={() =>
              void run("Add sections", async () => {
                const result = await api.selectSections(id, pdfId, [...chosen]);
                setCandidates(null);
                setChosen(new Set());
                return result;
              })
            }
            className="rounded-badge bg-primary px-3 py-1 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
          >
            Add {chosen.size} selected section{chosen.size === 1 ? "" : "s"}
          </button>
        </>
      )}
    </div>
  );
}


function UploadPdfControl({
  id,
  busy,
  run,
}: {
  id: string;
  busy: boolean;
  run: RunFn;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <input
        ref={inputRef}
        type="file"
        accept="application/pdf,.pdf"
        className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          void run(`Upload ${file.name}`, async () => {
            const result = await api.uploadPdf(id, file);
            if (inputRef.current) inputRef.current.value = "";
            return result;
          });
        }}
      />
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        className="rounded-badge bg-primary px-3 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
      >
        Upload PDF
      </button>
      <span className="text-xs text-ink-muted">
        PDF only, max 25 MB — sections are selected for scraping after upload
      </span>
    </div>
  );
}


function PdfsCard({
  id,
  pdfs,
  busy,
  run,
  selected,
  onToggle,
}: {
  id: string;
  pdfs: PdfRow[];
  busy: boolean;
  run: RunFn;
  selected: Set<number>;
  onToggle: (sectionId: number) => void;
}) {
  return (
    <Card title="PDF sources">
      <UploadPdfControl id={id} busy={busy} run={run} />
      {pdfs.length === 0 ? (
        <p className="text-sm text-ink-muted">No PDFs uploaded.</p>
      ) : (
        <div className="space-y-4">
          {pdfs.map((pdf) => (
            <div key={pdf.pdf_id} className="rounded-card border border-line p-3">
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium">{pdf.original_filename}</span>
                <span className="font-mono text-xs text-ink-muted">{pdf.pdf_id}</span>
                <StatusBadge status={pdf.status} />
                {pdf.status === "active" ? (
                  <Action
                    label="Remove"
                    destructive
                    busy={busy}
                    onClick={() =>
                      run("Remove PDF", () => api.removePdf(id, pdf.pdf_id), {
                        confirmText:
                          "Remove this PDF? Its staged chunks are retired (restorable, not deleted).",
                      })
                    }
                  />
                ) : (
                  <Action
                    label="Restore"
                    busy={busy}
                    onClick={() => run("Restore PDF", () => api.restorePdf(id, pdf.pdf_id))}
                  />
                )}
              </div>
              {pdf.status === "active" && (
                <SectionReviewPanel id={id} pdfId={pdf.pdf_id} busy={busy} run={run} />
              )}
              {pdf.sections.length > 0 && (
                <table className="w-full text-left text-sm">
                  <thead className="text-xs uppercase text-ink-muted">
                    <tr>
                      <th className="py-1 pr-2" title="select for scrape" />
                      <th className="py-1 pr-3">#</th>
                      <th className="py-1 pr-3">Heading</th>
                      <th className="py-1 pr-3">Type</th>
                      <th className="py-1 pr-3">Status</th>
                      <th className="py-1">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pdf.sections.map((section) => (
                      <tr key={section.id} className="border-t border-line">
                        <td className="py-1 pr-2">
                          {section.status === "active" && pdf.status === "active" && (
                            <input
                              type="checkbox"
                              aria-label={`select section ${section.section_index} for scrape`}
                              checked={selected.has(section.id)}
                              onChange={() => onToggle(section.id)}
                            />
                          )}
                        </td>
                        <td className="py-1 pr-3 text-xs">{section.section_index}</td>
                        <td className="py-1 pr-3">{section.heading ?? <em>preamble</em>}</td>
                        <td className="py-1 pr-3">
                          {section.data_type ? (
                            <StatusBadge tone="amber">{section.data_type}</StatusBadge>
                          ) : (
                            <span className="text-xs text-ink-muted">untagged</span>
                          )}
                        </td>
                        <td className="py-1 pr-3">
                          <StatusBadge status={section.status} />
                        </td>
                        <td className="py-1">
                          {section.status === "active" ? (
                            <Action
                              label="Remove"
                              destructive
                              busy={busy}
                              onClick={() =>
                                run("Remove section", () =>
                                  api.removeSection(id, pdf.pdf_id, section.id),
                                )
                              }
                            />
                          ) : (
                            <Action
                              label="Restore"
                              busy={busy}
                              onClick={() =>
                                run("Restore section", () =>
                                  api.restoreSection(id, pdf.pdf_id, section.id),
                                )
                              }
                            />
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
