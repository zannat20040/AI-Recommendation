// Presentation-only: human labels + thematic grouping for known permission
// keys. This is NOT the source of truth for which permissions exist --
// that's the real, live api.listAllPermissions() list (backed by
// app/services/admin_roles.py's ALL_PERMISSION_KEYS), fetched by
// app/settings/access-control/page.tsx and passed down as `allPermissions`.
// A key this file doesn't know about still renders (falls back to an
// "Other" group + an auto-derived label from the raw key) -- it's never
// silently hidden just because this map hasn't been updated for it yet,
// which is the real drift risk the old permissionGroups.ts (a hardcoded
// ALL_KEYS list, retired) could cause: a permission the backend genuinely
// grants becoming invisible/unmanageable in this UI.
const PERMISSION_LABELS: Record<string, string> = {
  "universities:read": "View universities",
  "universities:write": "Edit universities",
  "alumni:read": "View alumni",
  "alumni:write": "Edit alumni",
  "records:read": "View records",
  "leads:read": "View leads",
  "leads:review": "Review and approve leads",
  "admin:manage_users": "Manage users and roles",
  "files:write": "Upload files",
  "scrape_activity:read": "View scrape activity",
  "course_entries:read": "View courses and intakes",
  "course_entries:write": "Edit courses and intakes",
  "course_entries:delete": "Delete courses and intakes",
  "activity:read": "View team activity",
  "leads:delete": "Delete leads",
};

// Thematic, not prefix-based -- "Workspace" spans both universities:* and
// alumni:*, "Administration" spans both admin:* and files:*, so this can't
// be derived mechanically from the key string itself the way the label
// fallback below can. Matches the old permissionGroups.ts's real grouping
// exactly (verified against the current 9 real backend keys).
const GROUP_OF: Record<string, string> = {
  "universities:read": "workspace",
  "universities:write": "workspace",
  "alumni:read": "workspace",
  "alumni:write": "workspace",
  "records:read": "data",
  "leads:read": "data",
  "leads:review": "data",
  "admin:manage_users": "admin",
  "files:write": "admin",
  "scrape_activity:read": "workspace",
  "course_entries:read": "workspace",
  "course_entries:write": "workspace",
  "course_entries:delete": "workspace",
  "activity:read": "admin",
  "leads:delete": "data",
};

const GROUP_LABELS: Record<string, string> = {
  workspace: "Workspace",
  data: "Data",
  admin: "Administration",
};
const KNOWN_GROUP_ORDER = ["workspace", "data", "admin"];

function fallbackLabel(key: string): string {
  const [resource, action] = key.split(":");
  if (!action) return key;
  return `${action.charAt(0).toUpperCase()}${action.slice(1)} ${resource}`;
}

export type PermissionGroup = { key: string; label: string; perms: [string, string][] };

// Groups the REAL fetched key list -- never a hardcoded one.
export function groupPermissions(allPermissions: string[]): PermissionGroup[] {
  const byGroup = new Map<string, [string, string][]>();
  for (const permKey of allPermissions) {
    const groupKey = GROUP_OF[permKey] ?? "other";
    const label = PERMISSION_LABELS[permKey] ?? fallbackLabel(permKey);
    if (!byGroup.has(groupKey)) byGroup.set(groupKey, []);
    byGroup.get(groupKey)!.push([permKey, label]);
  }
  const orderedKeys = [
    ...KNOWN_GROUP_ORDER,
    ...[...byGroup.keys()].filter((g) => !KNOWN_GROUP_ORDER.includes(g)),
  ];
  return orderedKeys
    .filter((g) => byGroup.has(g))
    .map((g) => ({ key: g, label: GROUP_LABELS[g] ?? "Other", perms: byGroup.get(g)! }));
}
