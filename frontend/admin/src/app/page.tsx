"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, type UniversitySummary } from "@/lib/api";
import { CountPill, StatusBadge } from "@/components/StatusBadge";

export default function UniversitiesPage() {
  const [universities, setUniversities] = useState<UniversitySummary[] | null>(
    null,
  );
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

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
        <div className="overflow-x-auto rounded-card border border-line bg-surface">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-line text-xs uppercase text-ink-muted">
              <tr>
                <th className="px-3 py-2">University</th>
                <th className="px-3 py-2">Sources</th>
                <th className="px-3 py-2">Chunks</th>
                <th className="px-3 py-2">Delta</th>
                <th className="px-3 py-2">Actions</th>
              </tr>
            </thead>
            <tbody>
              {universities.map((u) => (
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
                    ) : u.has_unapplied_delta ? (
                      <StatusBadge tone="amber">pending review</StatusBadge>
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
    </div>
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
