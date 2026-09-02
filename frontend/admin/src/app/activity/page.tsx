"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type ActionLogEntry, type DailySummary, type LiveUser } from "@/lib/api";
import { toLocalDateParam } from "@/lib/api/activity";
import { IconChevronDown } from "@/components/icons";

const LIVE_POLL_MS = 15_000;

// "—" for genuinely zero activity (never opened the app that day) is a
// real, distinct state from "< 1m" (opened it briefly) -- collapsing
// both into "< 1m" reads as "was here for a moment" for someone who
// wasn't here at all.
function formatDuration(totalSeconds: number): string {
  if (totalSeconds === 0) return "—";
  if (totalSeconds < 60) return "< 1m";
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  if (hours === 0) return `${minutes}m`;
  return `${hours}h ${minutes}m`;
}

function formatTime12h(iso: string): string {
  return new Date(iso).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  });
}

function formatSince(iso: string): string {
  const elapsedMs = Date.now() - new Date(iso).getTime();
  const minutes = Math.max(0, Math.floor(elapsedMs / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function formatActionLabel(action: string): string {
  return action.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

function todayParam(): string {
  return toLocalDateParam(new Date());
}

export default function TeamActivityPage() {
  const [live, setLive] = useState<LiveUser[] | null>(null);
  const [date, setDate] = useState(todayParam());
  const [daily, setDaily] = useState<DailySummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedUser, setExpandedUser] = useState<string | null>(null);
  const [actionLog, setActionLog] = useState<ActionLogEntry[] | null>(null);
  const [logLoading, setLogLoading] = useState(false);

  const refreshLive = useCallback(() => {
    api
      .listLiveActivity()
      .then((rows) => setLive(rows))
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)));
  }, []);

  useEffect(() => {
    refreshLive();
    const interval = setInterval(refreshLive, LIVE_POLL_MS);
    return () => clearInterval(interval);
  }, [refreshLive]);

  useEffect(() => {
    let cancelled = false;
    setDaily(null);
    api
      .listDailyActivity(date)
      .then((rows) => {
        if (!cancelled) setDaily(rows);
      })
      .catch((exc) => {
        if (!cancelled) setError(exc instanceof Error ? exc.message : String(exc));
      });
    return () => {
      cancelled = true;
    };
  }, [date]);

  function toggleUser(userId: string) {
    if (expandedUser === userId) {
      setExpandedUser(null);
      setActionLog(null);
      return;
    }
    setExpandedUser(userId);
    setActionLog(null);
    setLogLoading(true);
    api
      .listUserActionLog(userId, date)
      .then((rows) => setActionLog(rows))
      .catch((exc) => setError(exc instanceof Error ? exc.message : String(exc)))
      .finally(() => setLogLoading(false));
  }

  return (
    <div className="w-full max-w-4xl mx-auto pt-[clamp(18px,2.5vw,30px)] px-[clamp(16px,3vw,32px)] pb-18 flex flex-col gap-4.5">
      <div>
        <h1 className="font-display text-[clamp(22px,2.6vw,27px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.12] text-pretty">
          Team Activity
        </h1>
        <p className="mt-1.5 max-w-[60ch] text-[13.5px] text-ink-muted">
          Who&apos;s active right now, and what the team worked on today.
        </p>
      </div>

      {error && (
        <div className="rounded-xl border border-status-red-line bg-status-red-bg px-4 py-3.5 text-[13px] font-semibold text-status-red-tint">
          {error}
        </div>
      )}

      {/* Live section */}
      <section className="bg-white border border-line rounded-xl overflow-hidden">
        <div className="py-4 px-5 border-b border-[#EEF0F5]">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Active right now
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint">
            Refreshes automatically every {LIVE_POLL_MS / 1000}s.
          </div>
        </div>
        {live === null ? (
          <p className="p-5 text-[13px] text-ink-muted">Loading…</p>
        ) : live.length === 0 ? (
          <p className="p-5 text-[13px] text-ink-muted">No one else is active right now.</p>
        ) : (
          <div className="flex flex-col">
            {live.map((u, i) => (
              <div
                key={u.user_id}
                className={`flex flex-col gap-1.5 py-3 px-5 ${
                  i < live.length - 1 ? "border-b border-[#F2F4F8]" : ""
                }`}
              >
                {/* Identity + "active Xm" always share one line (two simple
                    flex items); the current-page line gets its own row
                    below so a long path never squeezes the timestamp. */}
                <div className="flex items-center gap-3">
                  <span className="h-2 w-2 flex-none rounded-full bg-status-green-dot" />
                  <div className="flex-1 min-w-0">
                    <div className="text-[13px] font-semibold text-ink-strong truncate">
                      {u.email}
                    </div>
                    <div className="font-mono text-[11px] text-ink-subtle">{u.role_id}</div>
                  </div>
                  <div className="flex-none text-[11.5px] text-ink-faint whitespace-nowrap">
                    active {formatSince(u.active_since)}
                  </div>
                </div>
                <div className="pl-5 min-w-0 text-[12.5px] text-ink-muted truncate">
                  On <span className="font-mono text-ink-nav">{u.path}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Daily summary */}
      <section className="bg-white border border-line rounded-xl overflow-hidden">
        <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
              Daily summary
            </div>
            <div className="mt-1 text-[12.5px] text-ink-faint">
              Active time and work done, per staff member.
            </div>
          </div>
          <input
            type="date"
            value={date}
            max={todayParam()}
            onChange={(e) => {
              setDate(e.target.value);
              setExpandedUser(null);
              setActionLog(null);
            }}
            aria-label="Select date"
            className="h-9 rounded-lg border border-line bg-surface px-3 text-[13px] text-ink-black outline-none focus-visible:border-primary focus-visible:shadow-(--shadow-focus-ring)"
          />
        </div>

        {daily === null ? (
          <p className="p-5 text-[13px] text-ink-muted">Loading…</p>
        ) : daily.length === 0 ? (
          <p className="p-5 text-[13px] text-ink-muted">No staff accounts found.</p>
        ) : (
          <div className="flex flex-col">
            {daily.map((u, i) => {
              const totalActions = Object.values(u.action_counts).reduce((a, b) => a + b, 0);
              const isExpanded = expandedUser === u.user_id;
              return (
                <div key={u.user_id} className={i < daily.length - 1 ? "border-b border-[#F2F4F8]" : ""}>
                  <button
                    type="button"
                    onClick={() => toggleUser(u.user_id)}
                    className="w-full flex flex-col gap-2 py-3 px-5 text-left hover:bg-hover-subtle outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  >
                    {/* Row 1: identity + duration + chevron always share one
                        line, three simple flex items -- never a squeeze
                        point. Badges get their own full-width line below
                        instead of fighting this row for space, so they can
                        always wrap freely regardless of viewport width. */}
                    <div className="flex items-center gap-3">
                      <div className="flex-1 min-w-0">
                        <div className="text-[13px] font-semibold text-ink-strong truncate">
                          {u.email}
                        </div>
                        <div className="font-mono text-[11px] text-ink-subtle">{u.role_id}</div>
                      </div>
                      <div className="flex-none font-mono text-[12.5px] text-ink-nav whitespace-nowrap">
                        {formatDuration(u.active_seconds)}
                      </div>
                      <IconChevronDown
                        className={`h-3.5 w-3.5 flex-none text-ink-faint transition-transform ${
                          isExpanded ? "rotate-180" : ""
                        }`}
                      />
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {totalActions === 0 ? (
                        <span className="text-[12px] text-ink-faint">No actions logged</span>
                      ) : (
                        Object.entries(u.action_counts).map(([action, count]) => (
                          <span
                            key={action}
                            className="inline-flex items-center rounded-full border border-line bg-surface px-2 py-0.5 text-[11px] font-semibold text-ink-nav whitespace-nowrap"
                          >
                            {count} {formatActionLabel(action)}
                          </span>
                        ))
                      )}
                    </div>
                  </button>
                  {isExpanded && (
                    <div className="bg-surface px-5 py-3 border-t border-[#F2F4F8]">
                      {logLoading ? (
                        <p className="text-[12.5px] text-ink-muted">Loading…</p>
                      ) : !actionLog || actionLog.length === 0 ? (
                        <p className="text-[12.5px] text-ink-muted">
                          No actions logged on this date.
                        </p>
                      ) : (
                        <div className="flex flex-col gap-1.5">
                          {actionLog.map((entry) => (
                            <div key={entry.id} className="flex items-center gap-2.5 text-[12.5px]">
                              <span className="font-mono text-[11px] text-ink-subtle whitespace-nowrap">
                                {formatTime12h(entry.created_at)}
                              </span>
                              <span className="font-semibold text-ink-nav">
                                {formatActionLabel(entry.action)}
                              </span>
                              {entry.detail && (
                                <span className="text-ink-muted truncate">— {entry.detail}</span>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
