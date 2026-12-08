import { z } from "zod";
import { request } from "./client";

// Admin RBAC (2026-08-03) — real per-user accounts/roles/permissions,
// managed via this page itself rather than manual DB edits (requirement
// 2). Same /api/backend catch-all proxy as everything else above; that
// proxy already attaches the session header (see admin-session.ts).
export const AdminUserSchema = z.object({
  user_id: z.string(),
  email: z.string(),
  role_id: z.string(),
  is_active: z.boolean(),
});
export type AdminUser = z.infer<typeof AdminUserSchema>;

// One server-side page of staff accounts. `total` = rows matching role tab +
// search; `counts_by_role` = tab badges (search-independent); active/suspended
// are whole-table figures for the footer.
export const AdminUserPageSchema = z.object({
  items: z.array(AdminUserSchema),
  total: z.number(),
  page: z.number(),
  page_size: z.number(),
  counts_by_role: z.record(z.string(), z.number()),
  active: z.number(),
  suspended: z.number(),
});
export type AdminUserPage = z.infer<typeof AdminUserPageSchema>;

export const AdminRoleSchema = z.object({
  role_id: z.string(),
  display_name: z.string(),
  permission_keys: z.array(z.string()),
});
export type AdminRole = z.infer<typeof AdminRoleSchema>;

// RouteGuard (2026-08-04) -- the current user's own role + effective
// permissions, used purely to decide what to render client-side. Real
// enforcement is still require_permission on every actual data route.
export const MeSchema = z.object({
  email: z.string(),
  role_id: z.string(),
  permission_keys: z.array(z.string()),
});
export type Me = z.infer<typeof MeSchema>;

export const adminManagementApi = {
  // Admin RBAC (2026-08-03) -- /settings/user-management's own CRUD (moved
  // from /settings/users 2026-08-06), gated backend-side on the
  // 'admin:manage_users' permission.
  listAdminUsers: () => request(z.array(AdminUserSchema), "/admin-management/users"),
  listAdminUsersPage: (q: { page: number; pageSize: number; role?: string; search: string }) => {
    const params = new URLSearchParams({ page: String(q.page), page_size: String(q.pageSize) });
    if (q.role) params.set("role", q.role);
    if (q.search.trim()) params.set("search", q.search.trim());
    return request(AdminUserPageSchema, `/admin-management/users/page?${params.toString()}`);
  },
  createAdminUser: (email: string, password: string, roleId: string) =>
    request(AdminUserSchema, "/admin-management/users", {
      method: "POST",
      body: JSON.stringify({ email, password, role_id: roleId }),
    }),
  updateAdminUser: (userId: string, roleId: string, isActive: boolean) =>
    request(AdminUserSchema, `/admin-management/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify({ role_id: roleId, is_active: isActive }),
    }),
  listAdminRoles: () => request(z.array(AdminRoleSchema), "/admin-management/roles"),
  createAdminRole: (roleId: string, displayName: string) =>
    request(AdminRoleSchema, "/admin-management/roles", {
      method: "POST",
      body: JSON.stringify({ role_id: roleId, display_name: displayName }),
    }),
  setRolePermissions: (roleId: string, permissionKeys: string[]) =>
    request(AdminRoleSchema, `/admin-management/roles/${roleId}/permissions`, {
      method: "PATCH",
      body: JSON.stringify({ permission_keys: permissionKeys }),
    }),
  // 204 No Content on success. Blocked server-side with a 409 (surfaced as
  // an ApiError) while any real admin_users row still has this role --
  // real safety check, not just the frontend's own pre-check below.
  deleteAdminRole: (roleId: string) =>
    request(z.null(), `/admin-management/roles/${roleId}`, { method: "DELETE" }),
  // The "Remove account" trash icon's own action (2026-10, real gap: the
  // button existed with no handler and no backend route at all until now).
  // 204 on success; a 409 means you tried to delete your own account.
  deleteAdminUser: (userId: string) =>
    request(z.null(), `/admin-management/users/${userId}`, { method: "DELETE" }),
  listAllPermissions: () => request(z.array(z.string()), "/admin-management/permissions"),

  // The reset icon next to a user (2026-08-06) -- an authenticated admin
  // acting on someone else. Always reports `sent: true` once a real token
  // exists in Redis and the send was attempted; a delivery failure past
  // that point degrades silently server-side (see email.py), same as the
  // widget's own OTP send.
  triggerPasswordReset: (userId: string) =>
    request(z.object({ sent: z.boolean() }), `/admin-management/users/${userId}/reset-password`, {
      method: "POST",
    }),
};
