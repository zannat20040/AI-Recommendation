import { z } from "zod";
import { request } from "./client";

// Mirrors backend app/services/sidebar_counts.py. null means the role may not
// see that page, so its menu item gets no badge.
export const SidebarCountsSchema = z.object({
  universities: z.number().nullable(),
  alumni: z.number().nullable(),
  records: z.number().nullable(),
  leads: z.number().nullable(),
  roles: z.number().nullable(),
  users: z.number().nullable(),
  course_entries: z.number().nullable(),
});
export type SidebarCounts = z.infer<typeof SidebarCountsSchema>;

export const sidebarApi = {
  sidebarCounts: () => request(SidebarCountsSchema, "/admin/sidebar-counts"),
};
