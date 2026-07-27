"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { z } from "zod";
import { api, type UniversitySummary } from "@/lib/api";
import { validateCountry } from "@/lib/countries";
import {
  IconRefresh,
  IconPublish,
  IconCleanUp,
  IconTrash,
  IconSearch,
  IconPlus,
  IconCheck,
  IconAlert,
  IconX,
} from "@/components/icons";

const CreateUniversityForm = z.object({
  university_name: z
    .string()
    .trim()
    .min(1, "University name is required")
    .max(255, "University name must be 255 characters or fewer"),
  master_university_id: z
    .string()
    .trim()
    .max(50, "Id must be 50 characters or fewer")
    .regex(/^[a-z0-9][a-z0-9-]*$/i, "Id may only contain letters, digits and dashes")
    .optional()
    .or(z.literal("")),
  country: z
    .string()
    .trim()
    .max(100, "Country must be 100 characters or fewer")
    .optional()
    .or(z.literal(""))
    .transform((value, ctx) => {
      if (!value) return value;
      const result = validateCountry(value);
      if (!result.ok) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          message: `"${value}" is not a recognized country name`,
        });
        return z.NEVER;
      }
      return result.name;
    }),
});

function toTitleCase(value: string): string {
  return value
    .split(" ")
    .map((word) => (word ? word[0].toUpperCase() + word.slice(1).toLowerCase() : word))
    .join(" ");
}

// Segmented content-health bar: 4 real proportions, no verdict/label of our
// own on top of them -- the legend explains what each color means.
// indigo=scraped (live), cyan=staging (awaiting publish),
// amber=flagged+superseded (needs review), red=orphaned+purge_failed (issue).
function contentHealthSegments(u: UniversitySummary) {
  const { scraped, staging, flagged, superseded, orphaned, purge_failed } = u.chunks;
  const amber = flagged + superseded;
  const red = orphaned + purge_failed;
  return { scraped, staging, amber, red, total: scraped + staging + amber + red };
}

function ContentHealthBar(segments: ReturnType<typeof contentHealthSegments>) {
  const { scraped, staging, amber, red, total } = segments;
  if (total === 0) {
    return (
      <div className="flex items-center gap-2">
        <div className="h-1.5 w-24 rounded-full bg-line" />
        <span className="text-xs text-ink-muted">No content yet</span>
      </div>
    );
  }
  const pct = (n: number) => `${(n / total) * 100}%`;
  const label = `${scraped} synced, ${staging} ready, ${amber} needs review, ${red} issue`;
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      className="flex h-1.5 w-24 overflow-hidden rounded-full bg-line"
    >
      {scraped > 0 && <div className="bg-primary" style={{ width: pct(scraped) }} />}
      {staging > 0 && <div className="bg-brand" style={{ width: pct(staging) }} />}
      {amber > 0 && <div className="bg-health-amber" style={{ width: pct(amber) }} />}
      {red > 0 && <div className="bg-status-red" style={{ width: pct(red) }} />}
    </div>
  );
}

// Real counts, visible on the page at all times -- not hover/tooltip-only,
// so it works for touch and keyboard users too. Labels match the Legend
// (Synced/Ready/Needs review/Issue) rather than raw backend words
// (live/staging/flagged) since "Needs review"/"Issue" are each already a
// COMBINED bucket (flagged+superseded, orphaned+purge_failed) -- labeling
// just one sub-field would misstate what the number actually counts.
function ContentHealthCounts({ scraped, staging, amber, red }: Omit<ReturnType<typeof contentHealthSegments>, "total">) {
  const parts = [
    { count: scraped, label: "Synced", colorClass: "text-primary" },
    { count: staging, label: "Ready", colorClass: "text-brand" },
    { count: amber, label: "Needs review", colorClass: "text-health-amber" },
    { count: red, label: "Issue", colorClass: "text-status-red" },
  ].filter((p) => p.count > 0);
  if (parts.length === 0) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-1.5 font-mono text-[11px]">
      {parts.map((p, i) => (
        <span key={p.label} className="flex items-center gap-1.5">
          {i > 0 && (
            <span className="text-ink-muted" aria-hidden="true">
              ·
            </span>
          )}
          <span className={p.colorClass}>
            {p.count} {p.label}
          </span>
        </span>
      ))}
    </p>
  );
}

function LegendDot({ colorClass, label }: { colorClass: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5 whitespace-nowrap text-xs font-medium text-ink-muted">
      <span className={`h-2 w-2 shrink-0 rounded-full ${colorClass}`} />
      {label}
    </span>
  );
}

// Persistent, explicit-choice confirmation for the two irreversible actions
// -- replaces window.confirm() with a Sonner toast that never auto-dismisses
// (duration: Infinity) and requires a deliberate Cancel/Confirm click.
function confirmDestructive(message: string, confirmLabel: string, onConfirm: () => void) {
  toast.custom(
    (id) => (
      <div className="flex w-80 flex-col gap-3 rounded-card border border-line bg-surface p-4 text-sm text-ink shadow-xl">
        <p>{message}</p>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => toast.dismiss(id)}
            className="rounded-badge border border-line px-3 py-1.5 text-xs font-medium text-ink outline-none hover:bg-surface-subtle focus-visible:ring-2 focus-visible:ring-primary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => {
              toast.dismiss(id);
              onConfirm();
            }}
            className="rounded-badge bg-status-red px-3 py-1.5 text-xs font-medium text-white outline-none hover:bg-status-red/90 focus-visible:ring-2 focus-visible:ring-status-red"
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    ),
    { duration: Infinity },
  );
}

export default function UniversitiesPage() {
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(
    null,
  );
  // "banner" not "toast" -- this file already imports Sonner's `toast` for
  // the destructive-action confirmation popup; this is the unrelated,
  // dismissible inline success/error notice per the design reference.
  const [banner, setBanner] = useState<{ type: "success" | "error"; message: string } | null>(
    null,
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [countryFilter, setCountryFilter] = useState("");
  const [addOpen, setAddOpen] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setUniversities(await api.listUniversities());
      // only clear a STALE load error -- never stomp on a success banner an
      // action just set, since run() awaits this refresh() right after
      setBanner((prev) => (prev?.type === "error" ? null : prev));
    } catch {
      setBanner({
        type: "error",
        message: "We couldn't load the university list. Please try refreshing the page.",
      });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Country values are stored as free text (case as originally entered), so the
  // same real country can appear under more than one casing (e.g. a pre-existing
  // "united kingdom" row alongside newly-created "United Kingdom" ones — country
  // validation only normalizes going forward, existing rows are left as-is).
  // Dedupe case-insensitively for the dropdown; keep the lowercase form as the
  // filter key so either casing in the data matches it.
  const countryOptions = useMemo(() => {
    const byKey = new Map<string, string>();
    for (const u of universities ?? []) {
      if (!u.country) continue;
      const key = u.country.toLowerCase();
      if (!byKey.has(key)) byKey.set(key, toTitleCase(u.country));
    }
    return [...byKey.entries()]
      .map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label));
  }, [universities]);

  const filteredUniversities = useMemo(() => {
    if (!universities) return null;
    const query = search.trim().toLowerCase();
    return universities.filter((u) => {
      const matchesSearch =
        query === "" ||
        u.university_name.toLowerCase().includes(query) ||
        u.master_university_id.toLowerCase().includes(query);
      const matchesCountry =
        countryFilter === "" || (u.country?.toLowerCase() ?? "") === countryFilter;
      return matchesSearch && matchesCountry;
    });
  }, [universities, search, countryFilter]);

  async function run(
    id: string,
    actionLabel: string,
    action: () => Promise<unknown>,
    successMessage: string,
  ) {
    setBusy(id);
    setBanner(null);
    try {
      await action();
      setBanner({ type: "success", message: successMessage });
      await refresh();
    } catch (exc) {
      console.error(`${actionLabel} failed for ${id}:`, exc);
      setBanner({
        type: "error",
        message: `We couldn't ${actionLabel.toLowerCase()}. Please try again in a moment.`,
      });
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-5">
        <div>
          <div
            className="mb-2.5 text-[11px] font-bold uppercase tracking-[2px] text-brand"
            style={{ fontFamily: "var(--font-mono)" }}
          >
            Recommendation Engine
          </div>
          <h1
            className="text-4xl font-extrabold tracking-tight text-white"
            style={{ fontFamily: "var(--font-outfit), sans-serif" }}
          >
            Universities
          </h1>
          <p className="mt-2.5 max-w-md text-sm font-medium text-ink-muted">
            Manage the university data students are matched against.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setAddOpen((v) => !v)}
          aria-expanded={addOpen}
          className="flex shrink-0 items-center gap-2.5 rounded-2xl bg-primary px-6 py-4 text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
        >
          <span className="flex h-5 w-5 items-center justify-center rounded-md bg-white/20">
            <IconPlus className="h-3 w-3" />
          </span>
          Add a university
        </button>
      </div>

      {banner && (
        <div
          className={`flex items-center gap-3 rounded-2xl border px-4.5 py-3.5 ${
            banner.type === "success"
              ? "border-brand/30 bg-brand/10 text-brand-tint"
              : "border-status-red/30 bg-status-red/10 text-status-red-tint"
          }`}
        >
          <span
            className={`flex h-6.5 w-6.5 shrink-0 items-center justify-center rounded-full ${
              banner.type === "success" ? "bg-brand/20" : "bg-status-red/20"
            }`}
          >
            {banner.type === "success" ? (
              <IconCheck className="h-3.5 w-3.5" />
            ) : (
              <IconAlert className="h-3.5 w-3.5" />
            )}
          </span>
          <span className="text-sm font-semibold">{banner.message}</span>
          <button
            type="button"
            onClick={() => setBanner(null)}
            aria-label="Dismiss"
            className="ml-auto flex h-6 w-6 shrink-0 items-center justify-center rounded-lg opacity-60 outline-none hover:opacity-100 focus-visible:ring-2 focus-visible:ring-current"
          >
            <IconX className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {addOpen && (
        <CreateUniversityCard
          onCreated={async (name, id) => {
            setBanner({ type: "success", message: `${name} was added.` });
            setAddOpen(false);
            await refresh();
          }}
          onError={(detail) => {
            setBanner({ type: "error", message: detail });
          }}
        />
      )}

      <div className="flex flex-wrap items-center gap-3">
        <label className="relative min-w-60 flex-1">
          <IconSearch className="pointer-events-none absolute left-4 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by name or id…"
            aria-label="Search universities"
            className="w-full rounded-2xl border border-line bg-surface py-3.5 pl-11 pr-4 text-sm font-medium text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <select
          value={countryFilter}
          onChange={(e) => setCountryFilter(e.target.value)}
          aria-label="Filter by country"
          className="rounded-2xl border border-line bg-surface px-4 py-3.5 text-sm font-semibold text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          <option value="">All countries</option>
          {countryOptions.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
        <div className="ml-auto flex flex-wrap items-center gap-4 rounded-2xl bg-surface px-4.5 py-2.5">
          <span className="text-[10.5px] font-bold uppercase tracking-wide text-ink-muted">
            Legend
          </span>
          <LegendDot colorClass="bg-primary" label="Synced" />
          <LegendDot colorClass="bg-brand" label="Ready" />
          <LegendDot colorClass="bg-health-amber" label="Needs review" />
          <LegendDot colorClass="bg-status-red" label="Issue" />
        </div>
      </div>

      {universities === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : universities.length === 0 ? (
        <EmptyState
          icon={<IconPlus className="h-7 w-7" />}
          message="No universities yet. Add your first one to start matching students against it."
          actionLabel="Add a university"
          onAction={() => setAddOpen(true)}
        />
      ) : filteredUniversities && filteredUniversities.length === 0 ? (
        <EmptyState
          icon={<IconSearch className="h-7 w-7" />}
          message="No universities match your search."
          actionLabel="Clear filters"
          onAction={() => {
            setSearch("");
            setCountryFilter("");
          }}
        />
      ) : (
        <ul className="flex flex-col gap-3.5">
          {(filteredUniversities ?? []).map((u, index) => (
            <UniversityRow
              key={u.master_university_id}
              university={u}
              index={index}
              busy={busy === u.master_university_id}
              onRefreshData={() =>
                run(
                  u.master_university_id,
                  "refresh this university's data",
                  () => api.scrape(u.master_university_id),
                  `Refreshing ${u.university_name}'s data — this runs in the background.`,
                )
              }
              onPublishUpdates={() =>
                run(
                  u.master_university_id,
                  "publish the pending updates",
                  () => api.cutover(u.master_university_id),
                  `Publishing ${u.university_name}'s pending updates — this runs in the background.`,
                )
              }
              onCleanUp={() =>
                confirmDestructive(
                  `Clean up old content for ${u.university_name}? Content that's already been replaced or removed will be permanently deleted. This can't be undone.`,
                  "Clean up",
                  () =>
                    run(
                      u.master_university_id,
                      "clean up old content",
                      () => api.purge(u.master_university_id),
                      `Old content for ${u.university_name} is being cleaned up.`,
                    ),
                )
              }
              onDelete={() =>
                confirmDestructive(
                  `Permanently delete ${u.university_name} and everything stored for it? This can't be undone.`,
                  "Delete",
                  () =>
                    run(
                      u.master_university_id,
                      "delete this university",
                      () => api.deleteUniversity(u.master_university_id),
                      `${u.university_name} was deleted.`,
                    ),
                )
              }
            />
          ))}
        </ul>
      )}
    </div>
  );
}

function EmptyState({
  icon,
  message,
  actionLabel,
  onAction,
}: {
  icon: React.ReactNode;
  message: string;
  actionLabel: string;
  onAction: () => void;
}) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-2xl bg-surface px-6 py-16 text-center">
      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-primary/10 text-primary">
        {icon}
      </span>
      <p className="max-w-sm text-sm font-medium text-ink-muted">{message}</p>
      <button
        type="button"
        onClick={onAction}
        className="flex items-center gap-1.5 rounded-2xl bg-primary px-5 py-3 text-sm font-bold text-white outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-paper"
      >
        {actionLabel}
      </button>
    </div>
  );
}

// Purely decorative row-position marker (matches the design reference's
// monoBg/monoColor alternation) -- not tied to any real field, just the
// row's position in the current filtered list, so it doesn't claim to mean
// anything beyond "this is the Nth row right now."
const INDEX_COLOR_PAIRS = ["bg-primary/15 text-primary-tint", "bg-brand/15 text-brand-tint"] as const;

function UniversityRow({
  university: u,
  index,
  busy,
  onRefreshData,
  onPublishUpdates,
  onCleanUp,
  onDelete,
}: {
  university: UniversitySummary;
  index: number;
  busy: boolean;
  onRefreshData: () => void;
  onPublishUpdates: () => void;
  onCleanUp: () => void;
  onDelete: () => void;
}) {
  const segments = contentHealthSegments(u);
  return (
    <li className="flex flex-wrap items-center gap-5 rounded-2xl bg-surface px-6 py-5">
      <span
        aria-hidden="true"
        className={`flex h-10.5 w-10.5 shrink-0 items-center justify-center rounded-xl font-mono text-sm font-bold ${INDEX_COLOR_PAIRS[index % 2]}`}
      >
        {String(index + 1).padStart(2, "0")}
      </span>
      <div className="min-w-55 flex-1">
        <Link
          href={`/universities/${u.master_university_id}`}
          className="font-semibold text-ink outline-none hover:text-primary focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          {u.university_name}
        </Link>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-ink-muted">
          <span>{u.country ?? "Country not set"}</span>
          <span aria-hidden="true" className="opacity-30">
            /
          </span>
          <span className="font-mono text-ink-muted/80">{u.master_university_id}</span>
        </div>
      </div>

      <div className="min-w-37 flex flex-col gap-1.5">
        <ContentHealthBar {...segments} />
        <ContentHealthCounts {...segments} />
        {u.delta_check_failed && (
          <span className="text-xs font-medium text-status-red">
            Couldn&apos;t check for updates last time
          </span>
        )}
        {!u.delta_check_failed && u.pending_field_count > 0 && (
          <span className="text-xs font-semibold text-health-amber">
            {u.pending_field_count} update{u.pending_field_count === 1 ? "" : "s"} ready for
            review
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <IconActionButton label="Refresh data" icon={<IconRefresh />} disabled={busy} onClick={onRefreshData} severity="info" />
        <IconActionButton label="Publish updates" icon={<IconPublish />} disabled={busy} onClick={onPublishUpdates} severity="primary" />
        <IconActionButton label="Clean up" icon={<IconCleanUp />} disabled={busy} onClick={onCleanUp} severity="caution" />
        <SquareIconButton label="Delete" icon={<IconTrash />} disabled={busy} onClick={onDelete} />
      </div>
    </li>
  );
}

// Four distinct treatments, matching the design reference exactly -- these
// are not interchangeable severities, they read as four different kinds of
// action: "info" (Refresh) is a routine, reversible background job; "primary"
// (Publish) is the main affirmative action on the row so it's the one solid
// fill; "caution" (Clean up) reuses --color-health-amber, NOT the older
// --color-status-amber -- that one is muted/light-mode-oriented (built for
// /alumni's badges) and its hover-bg would flash pale cream against this
// page's dark cards. "destructive" (Delete) has no text treatment here
// because it renders as an icon-only square via SquareIconButton below.
const ACTION_BUTTON_CLASSES = {
  info: "border-brand/35 text-brand hover:bg-brand/10 focus-visible:ring-brand",
  primary: "border-primary bg-primary text-white hover:bg-primary/90 focus-visible:ring-primary",
  caution:
    "border-health-amber/40 text-health-amber hover:bg-health-amber/10 focus-visible:ring-health-amber",
} as const;

function IconActionButton({
  label,
  icon,
  onClick,
  disabled,
  severity,
}: {
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  severity: keyof typeof ACTION_BUTTON_CLASSES;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={label}
      className={`flex items-center gap-1.5 rounded-xl border px-3.5 py-2.5 text-xs font-semibold outline-none disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${ACTION_BUTTON_CLASSES[severity]}`}
    >
      {icon}
      <span className="hidden sm:inline">{label}</span>
    </button>
  );
}

// Delete is the one truly irreversible action on this row -- the reference
// renders it as a fixed-size square icon button with no text label at any
// width, distinct from the other three (which always pair icon + label).
function SquareIconButton({
  label,
  icon,
  onClick,
  disabled,
}: {
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      title={label}
      className="flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-xl border border-status-red/35 text-status-red outline-none hover:bg-status-red/10 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-status-red focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
    >
      {icon}
    </button>
  );
}

function CreateUniversityCard({
  onCreated,
  onError,
}: {
  onCreated: (name: string, id: string) => Promise<void>;
  onError: (detail: string) => void;
}) {
  const [name, setName] = useState("");
  const [id, setId] = useState("");
  const [country, setCountry] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [creating, setCreating] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const parsed = CreateUniversityForm.safeParse({
      university_name: name,
      master_university_id: id,
      country,
    });
    if (!parsed.success) {
      const errors: Record<string, string> = {};
      for (const issue of parsed.error.issues) {
        errors[String(issue.path[0])] = issue.message;
      }
      setFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    setCreating(true);
    try {
      const created = await api.createUniversity(
        parsed.data.university_name,
        parsed.data.master_university_id || undefined,
        parsed.data.country || undefined,
      );
      setName("");
      setId("");
      setCountry("");
      await onCreated(created.university_name, created.master_university_id);
    } catch (exc) {
      console.error("Create university failed:", exc);
      onError("We couldn't add this university. Please check the details and try again.");
    } finally {
      setCreating(false);
    }
  }

  return (
    <form onSubmit={submit} className="overflow-hidden rounded-2xl bg-surface" noValidate>
      <div className="flex items-center gap-2.5 bg-primary/10 px-6.5 py-4">
        <span className="h-1.5 w-1.5 rounded-sm bg-primary" />
        <span
          className="text-[11px] font-bold uppercase tracking-wide text-primary-tint"
          style={{ fontFamily: "var(--font-mono)" }}
        >
          New record
        </span>
      </div>
      <div className="grid gap-4 p-6.5 sm:grid-cols-[1.4fr_1fr_1fr_auto] sm:items-end">
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            University name
          </span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="University of Example"
            aria-invalid={!!fieldErrors.university_name}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.university_name && (
            <span className="text-xs text-status-red">{fieldErrors.university_name}</span>
          )}
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Id (optional)
          </span>
          <input
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="uni-example"
            aria-invalid={!!fieldErrors.master_university_id}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 font-mono text-xs text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.master_university_id && (
            <span className="text-xs text-status-red">{fieldErrors.master_university_id}</span>
          )}
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Country (optional)
          </span>
          <input
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            placeholder="United Kingdom"
            aria-invalid={!!fieldErrors.country}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
          {fieldErrors.country && (
            <span className="text-xs text-status-red">{fieldErrors.country}</span>
          )}
        </label>
        <button
          type="submit"
          disabled={creating}
          className="h-12 rounded-xl bg-brand px-7 text-sm font-bold text-paper outline-none hover:bg-brand/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {creating ? "Adding…" : "Add"}
        </button>
      </div>
    </form>
  );
}
