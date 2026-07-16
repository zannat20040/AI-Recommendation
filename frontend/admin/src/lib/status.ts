/**
 * Status → tone mapping, mirroring docs/design-tokens.md exactly.
 * Every place a status is rendered goes through this map — no ad hoc colors.
 */
export type Tone = "green" | "amber" | "red";

export const STATUS_TONE: Record<string, Tone> = {
  // green — live / healthy
  scraped: "green",
  active: "green",
  synced: "green",
  ok: "green",
  success: "green",
  applied: "green",
  // amber — pending / needs review
  staging: "amber",
  superseded: "amber",
  pending: "amber",
  pending_review: "amber",
  reviewed: "amber",
  running: "amber",
  enqueued: "amber",
  // green — alumni upload fully stored (row + embedding)
  stored: "green",
  // red — removed / error / attention
  flagged: "red",
  removed: "red",
  orphaned: "red",
  error: "red",
  failed: "red",
  degraded: "red",
};

export const TONE_CLASSES: Record<Tone, string> = {
  green: "text-status-green bg-status-green-bg border-status-green-line",
  amber: "text-status-amber bg-status-amber-bg border-status-amber-line",
  red: "text-status-red bg-status-red-bg border-status-red-line",
};

export function toneFor(status: string): Tone {
  return STATUS_TONE[status.toLowerCase()] ?? "amber";
}
