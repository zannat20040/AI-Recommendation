import { z } from "zod";
import { request } from "./client";

// Mirrors backend app/services/activity.py's Pydantic models exactly.

export const LiveUserSchema = z.object({
  user_id: z.string(),
  email: z.string(),
  role_id: z.string(),
  path: z.string(),
  active_since: z.string(),
});
export type LiveUser = z.infer<typeof LiveUserSchema>;

export const DailySummarySchema = z.object({
  user_id: z.string(),
  email: z.string(),
  role_id: z.string(),
  active_seconds: z.number(),
  action_counts: z.record(z.string(), z.number()),
});
export type DailySummary = z.infer<typeof DailySummarySchema>;

export const ActionLogEntrySchema = z.object({
  id: z.number(),
  action: z.string(),
  entity_type: z.string().nullable(),
  entity_id: z.string().nullable(),
  detail: z.string().nullable(),
  created_at: z.string(),
});
export type ActionLogEntry = z.infer<typeof ActionLogEntrySchema>;

// YYYY-MM-DD, matches the backend's `date` query param exactly (Date's
// own toISOString() drifts a day near midnight in a non-UTC timezone --
// building it from local getFullYear/Month/Date avoids that).
export function toLocalDateParam(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export const activityApi = {
  // Fire-and-forget from the caller's own perspective too -- the backend
  // route itself never returns an error status for a recording failure
  // (see app/api/routes/activity.py's own docstring), so callers don't
  // need their own try/catch around this either.
  sendHeartbeat: (path: string) =>
    request(z.unknown(), `/admin/activity/heartbeat`, {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  listLiveActivity: () => request(z.array(LiveUserSchema), `/admin/activity/live`),
  listDailyActivity: (date: string) =>
    request(z.array(DailySummarySchema), `/admin/activity/daily?date=${date}`),
  listUserActionLog: (userId: string, date: string) =>
    request(z.array(ActionLogEntrySchema), `/admin/activity/daily/${userId}/log?date=${date}`),
};
