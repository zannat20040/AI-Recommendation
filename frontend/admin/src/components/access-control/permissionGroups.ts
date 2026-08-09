export const PERMISSION_GROUPS = [
  {
    key: "workspace", label: "Workspace",
    perms: [
      ["universities:read", "View universities"],
      ["universities:write", "Edit universities"],
      ["alumni:read", "View alumni"],
      ["alumni:write", "Edit alumni"],
    ],
  },
  {
    key: "data", label: "Data",
    perms: [
      ["records:read", "View records"],
      ["leads:read", "View leads"],
      ["leads:review", "Review and approve leads"],
    ],
  },
  {
    key: "admin", label: "Administration",
    perms: [
      ["admin:manage_users", "Manage users and roles"],
      ["files:write", "Upload files"],
    ],
  },
];

export const ALL_KEYS = PERMISSION_GROUPS.reduce((a: string[], g) => a.concat(g.perms.map((p) => p[0])), []);
