"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { z } from "zod";
import { api, type UniversitySummary } from "@/lib/api";
import { validateCountry } from "@/lib/countries";
import { CountPill, StatusBadge } from "@/components/StatusBadge";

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

export default function UniversitiesPage() {
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(
    null,
  );
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [countryFilter, setCountryFilter] = useState("");

  const refresh = useCallback(async () => {
    try {
      setUniversities(await api.listUniversities());
      setError(null);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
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
    label: string,
    action: () => Promise<unknown>,
    confirmText?: string,
  ) {
    if (confirmText && !window.confirm(confirmText)) return;
    setBusy(id);
    setMessage(null);
    setError(null);
    try {
      await action();
      setMessage(`${label} — done for ${id}`);
      await refresh();
    } catch (exc) {
      setError(
        `${label} failed for ${id}: ${exc instanceof Error ? exc.message : String(exc)}`,
      );
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-4">
      <h1 className="font-display text-xl font-semibold text-primary">Universities</h1>
      <CreateUniversityCard
        onCreated={async (name, id) => {
          setMessage(`Created ${name} (${id})`);
          setError(null);
          await refresh();
        }}
        onError={(detail) => {
          setError(detail);
          setMessage(null);
        }}
      />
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
      {universities === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : universities.length === 0 ? (
        <p className="text-sm text-ink-muted">
          No universities yet — create one via the API.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
                Search
              </span>
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Name or id…"
                className="w-56 rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
                Country
              </span>
              <select
                value={countryFilter}
                onChange={(e) => setCountryFilter(e.target.value)}
                className="w-48 rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
              >
                <option value="">All countries</option>
                {countryOptions.map((c) => (
                  <option key={c.value} value={c.value}>
                    {c.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {filteredUniversities && filteredUniversities.length === 0 ? (
            <p className="text-sm text-ink-muted">No universities match these filters.</p>
          ) : (
            <div className="overflow-x-auto rounded-card border border-line bg-surface">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-line text-xs uppercase text-ink-muted">
                  <tr>
                    <th className="px-3 py-2">University</th>
                    <th className="px-3 py-2">Country</th>
                    <th className="px-3 py-2">Sources</th>
                    <th className="px-3 py-2">Chunks</th>
                    <th className="px-3 py-2">Delta</th>
                    <th className="px-3 py-2">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {(filteredUniversities ?? []).map((u) => (
                    <tr
                      key={u.master_university_id}
                      className="border-b border-line last:border-0"
                    >
                      <td className="px-3 py-2">
                        <Link
                          href={`/universities/${u.master_university_id}`}
                          className="font-medium text-brand hover:text-primary"
                        >
                          {u.university_name}
                        </Link>
                        <div className="font-mono text-xs text-ink-muted">
                          {u.master_university_id}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        {u.country ?? <span className="text-ink-muted">—</span>}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap gap-1">
                          <CountPill label="urls" count={u.active_urls} tone="green" />
                          <CountPill label="pdfs" count={u.active_pdfs} tone="green" />
                          <CountPill
                            label="removed"
                            count={u.removed_urls}
                            tone="red"
                          />
                          <CountPill
                            label="scrape errors"
                            count={u.urls_with_errors}
                            tone="red"
                          />
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap gap-1">
                          <CountPill
                            label="staging"
                            count={u.chunks.staging}
                            tone="amber"
                          />
                          <CountPill label="live" count={u.chunks.scraped} tone="green" />
                          <CountPill
                            label="flagged"
                            count={u.chunks.flagged}
                            tone="red"
                          />
                          <CountPill
                            label="superseded"
                            count={u.chunks.superseded}
                            tone="amber"
                          />
                          <CountPill
                            label="orphaned"
                            count={u.chunks.orphaned}
                            tone="red"
                          />
                          <CountPill
                            label="purge retry"
                            count={u.chunks.purge_failed}
                            tone="red"
                          />
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        {u.delta_check_failed ? (
                          <StatusBadge tone="red">check failed</StatusBadge>
                        ) : u.pending_field_count > 0 ? (
                          <StatusBadge tone="amber">{u.pending_field_count} pending</StatusBadge>
                        ) : (
                          <span className="text-xs text-ink-muted">—</span>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap gap-1">
                          <ActionButton
                            label="Scrape"
                            disabled={busy === u.master_university_id}
                            onClick={() =>
                              run(u.master_university_id, "Scrape enqueued", () =>
                                api.scrape(u.master_university_id),
                              )
                            }
                          />
                          <ActionButton
                            label="Cutover"
                            disabled={busy === u.master_university_id}
                            onClick={() =>
                              run(u.master_university_id, "Cutover enqueued", () =>
                                api.cutover(u.master_university_id),
                              )
                            }
                          />
                          <ActionButton
                            label="Purge"
                            destructive
                            disabled={busy === u.master_university_id}
                            onClick={() =>
                              run(
                                u.master_university_id,
                                "Purge",
                                () => api.purge(u.master_university_id),
                                `Hard-delete all retired content of ${u.university_name}? This cannot be undone.`,
                              )
                            }
                          />
                          <ActionButton
                            label="Delete"
                            destructive
                            disabled={busy === u.master_university_id}
                            onClick={() =>
                              run(
                                u.master_university_id,
                                "Delete entity",
                                () => api.deleteUniversity(u.master_university_id),
                                `Delete ${u.university_name} entirely (vectors first, then all rows)? This cannot be undone.`,
                              )
                            }
                          />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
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
      onError(
        `Create university failed: ${exc instanceof Error ? exc.message : String(exc)}`,
      );
    } finally {
      setCreating(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      className="rounded-card border border-line bg-surface p-4"
      noValidate
    >
      <h2 className="mb-3 text-base font-semibold">Create university</h2>
      <div className="flex flex-wrap items-start gap-3">
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
            University name
          </span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="University of Example"
            className="w-72 rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
          />
          {fieldErrors.university_name && (
            <span className="text-xs text-status-red">{fieldErrors.university_name}</span>
          )}
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
            Id (optional — generated if blank)
          </span>
          <input
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="uni-example"
            className="w-56 rounded-badge border border-line bg-surface px-2 py-1.5 font-mono text-xs"
          />
          {fieldErrors.master_university_id && (
            <span className="text-xs text-status-red">
              {fieldErrors.master_university_id}
            </span>
          )}
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium uppercase tracking-wide text-ink-muted">
            Country (optional)
          </span>
          <input
            value={country}
            onChange={(e) => setCountry(e.target.value)}
            placeholder="United Kingdom"
            className="w-56 rounded-badge border border-line bg-surface px-2 py-1.5 text-sm"
          />
          {fieldErrors.country && (
            <span className="text-xs text-status-red">{fieldErrors.country}</span>
          )}
        </label>
        <button
          type="submit"
          disabled={creating}
          className="mt-5 rounded-badge bg-primary px-3 py-1.5 text-sm font-medium text-white hover:bg-brand disabled:opacity-50"
        >
          {creating ? "Creating…" : "Create"}
        </button>
      </div>
    </form>
  );
}

function ActionButton({
  label,
  onClick,
  disabled,
  destructive,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  destructive?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`rounded-badge border px-2 py-1 text-xs font-medium disabled:opacity-50 ${
        destructive
          ? "border-status-red-line text-status-red hover:bg-status-red-bg"
          : "border-line text-ink hover:bg-surface-subtle"
      }`}
    >
      {label}
    </button>
  );
}
