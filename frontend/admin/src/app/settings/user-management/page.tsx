"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { api, type AdminRole, type AdminUser } from "@/lib/api";

export default function SettingsUsersPage() {
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [roles, setRoles] = useState<AdminRole[] | null>(null);
  const [banner, setBanner] = useState<{ type: "success" | "error"; message: string } | null>(null);

  const refresh = useCallback(async () => {
    try {
      // Still needs the real role list, just for the "Role" <select> on
      // each account -- role/permission MANAGEMENT itself lives on its own
      // /settings/access-control route, listAdminRoles() is unchanged. This
      // page itself moved from /settings/users to /settings/user-management
      // on 2026-08-06 (own sidebar route, "Staff accounts" content/logic
      // untouched).
      const [u, r] = await Promise.all([api.listAdminUsers(), api.listAdminRoles()]);
      setUsers(u);
      setRoles(r);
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
          className="text-4xl font-extrabold tracking-tight text-ink"
          style={{ fontFamily: "var(--font-outfit), sans-serif" }}
        >
          Staff accounts
        </h1>
        <p className="mt-2.5 max-w-md text-sm font-medium text-ink-muted">
          Create staff accounts and assign roles. To edit what a role can do, see Access control.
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
        className="text-lg font-bold text-ink"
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
