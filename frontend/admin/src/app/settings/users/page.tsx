"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, type AdminRole, type AdminUser } from "@/lib/api";

export default function SettingsUsersPage() {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [roles, setRoles] = useState<AdminRole[] | null>(null);
  const [allPermissions, setAllPermissions] = useState<string[] | null>(null);
  const [banner, setBanner] = useState<{ type: "success" | "error"; message: string } | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [u, r, p] = await Promise.all([
        api.listAdminUsers(),
        api.listAdminRoles(),
        api.listAllPermissions(),
      ]);
      setUsers(u);
      setRoles(r);
      setAllPermissions(p);
    } catch {
      setBanner({ type: "error", message: "We couldn't load users and roles. Please refresh." });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const roleOptions = useMemo(() => roles ?? [], [roles]);

  return (
    <div className="space-y-8">
      <div>
        <div
          className="mb-2.5 text-[11px] font-bold uppercase tracking-[2px] text-brand"
          style={{ fontFamily: "var(--font-mono)" }}
        >
          Admin access
        </div>
        <h1
          className="text-4xl font-extrabold tracking-tight text-white"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          Users &amp; roles
        </h1>
        <p className="mt-2.5 max-w-md text-sm font-medium text-ink-muted">
          Create staff accounts, assign roles, and control which actions each role can take.
        </p>
      </div>

      {banner && (
        <div
          className={`rounded-2xl border px-4.5 py-3.5 text-sm font-semibold ${
            banner.type === "success"
              ? "border-brand/30 bg-brand/10 text-brand-tint"
              : "border-status-red/30 bg-status-red/10 text-status-red-tint"
          }`}
        >
          {banner.message}
        </div>
      )}

      <UsersSection
        users={users}
        roleOptions={roleOptions}
        onChanged={refresh}
        onBanner={setBanner}
      />
      <RolesSection
        roles={roles}
        allPermissions={allPermissions}
        onChanged={refresh}
        onBanner={setBanner}
      />
    </div>
  );
}

function UsersSection({
  users,
  roleOptions,
  onChanged,
  onBanner,
}: {
  users: AdminUser[] | null;
  roleOptions: AdminRole[];
  onChanged: () => Promise<void>;
  onBanner: (b: { type: "success" | "error"; message: string }) => void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [roleId, setRoleId] = useState("admin");
  const [creating, setCreating] = useState(false);

  async function createUser(event: React.FormEvent) {
    event.preventDefault();
    setCreating(true);
    try {
      await api.createAdminUser(email, password, roleId);
      setEmail("");
      setPassword("");
      onBanner({ type: "success", message: `${email} was added.` });
      await onChanged();
    } catch (exc) {
      onBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't create that account.",
      });
    } finally {
      setCreating(false);
    }
  }

  async function toggleActive(user: AdminUser) {
    try {
      await api.updateAdminUser(user.user_id, user.role_id, !user.is_active);
      await onChanged();
    } catch (exc) {
      onBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't update that account.",
      });
    }
  }

  async function changeRole(user: AdminUser, newRoleId: string) {
    try {
      await api.updateAdminUser(user.user_id, newRoleId, user.is_active);
      await onChanged();
    } catch (exc) {
      onBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't update that account.",
      });
    }
  }

  return (
    <section className="space-y-4">
      <h2
        className="text-lg font-bold text-white"
        style={{ fontFamily: "var(--font-outfit), sans-serif" }}
      >
        Staff accounts
      </h2>

      <form
        onSubmit={createUser}
        className="grid gap-4 rounded-2xl bg-surface p-6.5 sm:grid-cols-[1.3fr_1fr_1fr_auto] sm:items-end"
      >
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Email</span>
          <input
            type="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Initial password
          </span>
          <input
            type="password"
            required
            minLength={12}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">Role</span>
          <select
            value={roleId}
            onChange={(e) => setRoleId(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          >
            {roleOptions.map((r) => (
              <option key={r.role_id} value={r.role_id}>
                {r.display_name}
              </option>
            ))}
          </select>
        </label>
        <button
          type="submit"
          disabled={creating}
          className="h-12 rounded-xl bg-primary px-6 text-sm font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {creating ? "Adding…" : "Add account"}
        </button>
      </form>

      {users === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : (
        <ul className="flex flex-col gap-2.5">
          {users.map((user) => (
            <li
              key={user.user_id}
              className="flex flex-wrap items-center gap-4 rounded-2xl bg-surface px-5 py-4"
            >
              <div className="min-w-52 flex-1">
                <p className="font-semibold text-ink">{user.email}</p>
                <p className="font-mono text-xs text-ink-muted/80">{user.user_id}</p>
              </div>
              <select
                value={user.role_id}
                onChange={(e) => changeRole(user, e.target.value)}
                className="rounded-xl border border-line bg-paper px-3 py-2 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                {roleOptions.map((r) => (
                  <option key={r.role_id} value={r.role_id}>
                    {r.display_name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => toggleActive(user)}
                className={`rounded-xl border px-3.5 py-2 text-xs font-bold outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-surface ${
                  user.is_active
                    ? "border-brand/35 text-brand hover:bg-brand/10 focus-visible:ring-brand"
                    : "border-status-red/35 text-status-red hover:bg-status-red/10 focus-visible:ring-status-red"
                }`}
              >
                {user.is_active ? "Active" : "Disabled"}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RolesSection({
  roles,
  allPermissions,
  onChanged,
  onBanner,
}: {
  roles: AdminRole[] | null;
  allPermissions: string[] | null;
  onChanged: () => Promise<void>;
  onBanner: (b: { type: "success" | "error"; message: string }) => void;
}) {
  const [roleId, setRoleId] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [creating, setCreating] = useState(false);

  async function createRole(event: React.FormEvent) {
    event.preventDefault();
    setCreating(true);
    try {
      await api.createAdminRole(roleId, displayName);
      setRoleId("");
      setDisplayName("");
      onBanner({ type: "success", message: `Role "${displayName}" was created.` });
      await onChanged();
    } catch (exc) {
      onBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't create that role.",
      });
    } finally {
      setCreating(false);
    }
  }

  return (
    <section className="space-y-4">
      <h2
        className="text-lg font-bold text-white"
        style={{ fontFamily: "var(--font-outfit), sans-serif" }}
      >
        Roles &amp; permissions
      </h2>

      <form
        onSubmit={createRole}
        className="grid gap-4 rounded-2xl bg-surface p-6.5 sm:grid-cols-[1fr_1.3fr_auto] sm:items-end"
      >
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Role id
          </span>
          <input
            required
            placeholder="counsellor"
            value={roleId}
            onChange={(e) => setRoleId(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 font-mono text-xs text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <label className="flex flex-col gap-2 text-sm">
          <span className="text-[11px] font-bold uppercase tracking-wide text-ink-muted">
            Display name
          </span>
          <input
            required
            placeholder="Counsellor"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            className="rounded-xl border border-line bg-paper px-3.5 py-3 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-primary"
          />
        </label>
        <button
          type="submit"
          disabled={creating}
          className="h-12 rounded-xl bg-brand px-6 text-sm font-bold text-paper outline-none hover:bg-brand/90 disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {creating ? "Creating…" : "New role"}
        </button>
      </form>

      {roles === null || allPermissions === null ? (
        <p className="text-sm text-ink-muted">Loading…</p>
      ) : (
        <ul className="flex flex-col gap-4">
          {roles.map((role) => (
            <RoleCard
              key={role.role_id}
              role={role}
              allPermissions={allPermissions}
              onChanged={onChanged}
              onBanner={onBanner}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function RoleCard({
  role,
  allPermissions,
  onChanged,
  onBanner,
}: {
  role: AdminRole;
  allPermissions: string[];
  onChanged: () => Promise<void>;
  onBanner: (b: { type: "success" | "error"; message: string }) => void;
}) {
  const [selected, setSelected] = useState<Set<string>>(new Set(role.permission_keys));
  const [saving, setSaving] = useState(false);

  // Re-sync if the role's real saved permissions change underneath us
  // (e.g. another admin just saved a different set).
  useEffect(() => {
    setSelected(new Set(role.permission_keys));
  }, [role.permission_keys]);

  function toggle(key: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function save() {
    setSaving(true);
    try {
      await api.setRolePermissions(role.role_id, [...selected]);
      onBanner({ type: "success", message: `Permissions saved for ${role.display_name}.` });
      await onChanged();
    } catch (exc) {
      onBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't save those permissions.",
      });
    } finally {
      setSaving(false);
    }
  }

  const dirty =
    selected.size !== role.permission_keys.length ||
    role.permission_keys.some((k) => !selected.has(k));

  return (
    <li className="rounded-2xl bg-surface p-6.5">
      <div className="mb-4 flex items-center justify-between gap-3">
        <div>
          <p className="font-semibold text-ink">{role.display_name}</p>
          <p className="font-mono text-xs text-ink-muted/80">{role.role_id}</p>
        </div>
        <button
          type="button"
          onClick={save}
          disabled={saving || !dirty}
          className="rounded-xl bg-primary px-4.5 py-2.5 text-xs font-bold text-white outline-none hover:bg-primary/90 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
        >
          {saving ? "Saving…" : "Save permissions"}
        </button>
      </div>
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
        {allPermissions.map((key) => (
          <label
            key={key}
            className="flex items-center gap-2 rounded-xl border border-line px-3 py-2.5 text-xs font-medium text-ink"
          >
            <input
              type="checkbox"
              checked={selected.has(key)}
              onChange={() => toggle(key)}
              className="h-4 w-4 rounded border-line accent-primary"
            />
            <span className="font-mono">{key}</span>
          </label>
        ))}
      </div>
    </li>
  );
}
