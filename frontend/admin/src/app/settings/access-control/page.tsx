"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type AdminRole, type AdminUser } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";

const PERMISSION_GROUPS = [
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

const ALL_KEYS = PERMISSION_GROUPS.reduce((a: string[], g) => a.concat(g.perms.map((p) => p[0])), []);

const ROLE_ACCENT_CLASSES = ["bg-primary", "bg-brand", "bg-[#7C3AED]", "bg-[#DB2777]", "bg-[#C2810B]", "bg-[#0E7490]"];
const BANNER_CLASSES = { success: "border-brand/30 bg-brand/10 text-brand-tint", error: "border-status-red/30 bg-status-red/10 text-status-red-tint" };

export default function AccessControlPage() {
  const [roles, setRoles] = useState<AdminRole[] | null>(null);
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [allPermissions, setAllPermissions] = useState<string[] | null>(null);
  const [banner, setBanner] = useState<{ type: "success" | "error"; message: string } | null>(null);
  const [activeRoleId, setActiveRoleId] = useState<string | null>(null);
  const [draft, setDraft] = useState<string[] | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const [newId, setNewId] = useState("");
  const [newName, setNewName] = useState("");
  const [saving, setSaving] = useState(false);
  const [creating, setCreating] = useState(false);
  const [deletingRoleId, setDeletingRoleId] = useState<string | null>(null);
  const [twoCol, setTwoCol] = useState(true);
  const [narrow, setNarrow] = useState(false);

  useEffect(() => {
    function sync() { setNarrow(window.innerWidth < 1040); setTwoCol(window.innerWidth >= 760); }
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, []);

  const refresh = useCallback(async () => {
    try {
      // Real users list too, not just roles -- backs the "N users still
      // have this role" check below with real, current data instead of a
      // frontend guess.
      const [r, u] = await Promise.all([api.listAdminRoles(), api.listAdminUsers()]);
      setRoles(r);
      setUsers(u);
      if (!activeRoleId || !r.find((x) => x.role_id === activeRoleId)) {
        if (r.length > 0) setActiveRoleId(r[0].role_id);
      }
    } catch {
      setBanner({ type: "error", message: "We couldn't load roles and permissions. Please refresh." });
    }
  }, [activeRoleId]);

  useEffect(() => {
    void refresh();
    api.listAllPermissions().then(setAllPermissions).catch(() => setAllPermissions([]));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const activeRole = roles?.find((r) => r.role_id === activeRoleId) ?? null;
  const isAdmin = activeRole?.role_id === "admin";
  const currentPerms = draft ?? activeRole?.permission_keys ?? [];
  const dirty = draft !== null && activeRole !== null &&
    (draft.length !== activeRole.permission_keys.length ||
      draft.some((k) => !activeRole.permission_keys.includes(k)));

  async function save() {
    if (!dirty || !activeRole || isAdmin) return;
    setSaving(true);
    try {
      await api.setRolePermissions(activeRole.role_id, [...draft]);
      setBanner({ type: "success", message: `Permissions saved for ${activeRole.display_name}.` });
      await refresh();
      setDraft(null);
    } catch (exc) {
      setBanner({ type: "error", message: exc instanceof Error ? exc.message : "We couldn't save those permissions." });
    } finally {
      setSaving(false);
    }
  }

  async function createRole() {
    const id = (newId || "").trim() || "new_role";
    const name = (newName || "").trim() || "New role";
    if (roles?.some((r) => r.role_id === id)) {
      setBanner({ type: "error", message: "That role id already exists." });
      return;
    }
    setCreating(true);
    try {
      await api.createAdminRole(id, name);
      setBanner({ type: "success", message: `Created ${name}.` });
      setNewOpen(false);
      setNewId("");
      setNewName("");
      setActiveRoleId(id);
      await refresh();
    } catch (exc) {
      setBanner({ type: "error", message: exc instanceof Error ? exc.message : "We couldn't create that role." });
    } finally {
      setCreating(false);
    }
  }

  function usersForRole(roleId: string): AdminUser[] {
    return (users ?? []).filter((u) => u.role_id === roleId);
  }

  // Proactive frontend check, purely for a smoother UX (surfaces the block
  // before even attempting the request) -- the real enforcement is
  // DELETE /admin-management/roles/{role_id} itself, which re-checks this
  // server-side and 409s regardless of what this function decides.
  function requestDeleteRole(role: AdminRole) {
    const assigned = usersForRole(role.role_id);
    if (assigned.length > 0) {
      const shown = assigned
        .slice(0, 5)
        .map((u) => u.email)
        .join(", ");
      const more = assigned.length > 5 ? `, and ${assigned.length - 5} more` : "";
      setBanner({
        type: "error",
        message: `${assigned.length} user(s) still have the "${role.display_name}" role (${shown}${more}). Reassign them to a different role before deleting it.`,
      });
      return;
    }
    confirmAction({
      title: "Delete this role?",
      description: `"${role.display_name}" will be permanently deleted. This can't be undone.`,
      confirmLabel: "Delete role",
      destructive: true,
      onConfirm: () => void performDeleteRole(role),
    });
  }

  async function performDeleteRole(role: AdminRole) {
    setDeletingRoleId(role.role_id);
    try {
      await api.deleteAdminRole(role.role_id);
      setBanner({ type: "success", message: `Deleted ${role.display_name}.` });
      await refresh();
    } catch (exc) {
      setBanner({
        type: "error",
        message: exc instanceof Error ? exc.message : "We couldn't delete that role.",
      });
    } finally {
      setDeletingRoleId(null);
    }
  }

  return (
    <div className="w-full max-w-[1180px] mx-auto pt-[clamp(22px,3vw,36px)] px-[clamp(16px,3vw,32px)] pb-24 flex flex-col gap-5.5">
      {/* Header */}
      <div className="flex flex-wrap items-start gap-4">
        <div className="flex-[1_1_340px] min-w-65">
          <h1 className="m-0 font-display text-[clamp(23px,3vw,28px)] font-bold tracking-[-0.035em] text-ink-strong leading-[1.15]">Access control</h1>
          <p className="mt-1.5 text-[13.5px] text-ink-muted max-w-[62ch] text-pretty">
            Roles decide what each teammate can see and change. Pick a role on the left, then grant only the permissions that role genuinely needs.
          </p>
        </div>
        <button
          type="button"
          onClick={() => { setNewOpen(true); setNewId(""); setNewName(""); }}
          className="flex-none inline-flex items-center gap-2 h-9 px-3.5 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold whitespace-nowrap cursor-pointer hover:bg-primary"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>
          New role
        </button>
      </div>

      {banner && (
        <div className={`flex items-start gap-2.5 rounded-xl border py-3.5 px-4 text-[13px] font-semibold ${BANNER_CLASSES[banner.type]}`}>
          {banner.message}
        </div>
      )}

      {roles ? (
        <div className="flex flex-wrap items-start gap-5">
          {/* Left: role list */}
          <div className="flex-[1_1_260px] min-w-62.5 flex flex-col gap-2">
            <div className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle px-0.5 pb-0.5">Roles</div>
            {roles.map((r, i) => {
              const isActive = r.role_id === activeRoleId;
              const accentClass = ROLE_ACCENT_CLASSES[i % ROLE_ACCENT_CLASSES.length];
              const perms = (isActive && draft ? draft : r.permission_keys).length;
              return (
                <button
                  key={r.role_id}
                  type="button"
                  onClick={() => { setActiveRoleId(r.role_id); setDraft(null); }}
                  className={`text-left flex items-center gap-3 w-full py-3 px-3.5 rounded-[10px] font-sans cursor-pointer hover:border-[#C9D5EC] border ${isActive ? "border-[#C0D0EC] bg-[#EEF2FB] shadow-[0_1px_0_rgba(23,53,110,.04)]" : "border-line bg-surface shadow-none"}`}
                >
                  <div className={`w-8 h-8 flex-none rounded-lg grid place-items-center ${isActive ? `${accentClass} text-white` : "bg-hover-subtle text-ink-faint"}`}>
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3 4 6v6c0 5 3.4 8.4 8 9 4.6-.6 8-4 8-9V6Z"></path></svg>
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="text-[13.5px] font-semibold text-ink-strong whitespace-nowrap overflow-hidden text-ellipsis">{r.display_name}</div>
                    <div className="mt-0.5 font-mono text-[11px] text-[#8A93A3] whitespace-nowrap overflow-hidden text-ellipsis">{r.role_id}</div>
                  </div>
                  <div className="flex-none text-right">
                    <div className="text-[12px] font-semibold text-ink-nav">{perms}/{ALL_KEYS.length}</div>
                    <div className="mt-0.5 text-[11px] text-ink-subtle">grants</div>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Right: permissions panel */}
          {activeRole && (
            <div className="flex-[2_1_520px] min-w-75 bg-surface border border-line rounded-xl flex flex-col">
              {/* Panel header */}
              <div className="flex flex-wrap items-center gap-3 py-4 px-5 border-b border-[#EEF0F5]">
                <div className="flex-[1_1_200px] min-w-0">
                  <div className="font-display text-[16px] font-bold tracking-[-0.025em] text-ink-strong">{activeRole.display_name}</div>
                  <div className="mt-0.75 font-mono text-[11.5px] text-[#8A93A3]">{activeRole.role_id}</div>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`text-[12px] whitespace-nowrap ${!isAdmin && dirty ? "text-[#B4791A]" : "text-ink-subtle"}`}>
                    {isAdmin ? "" : dirty ? "Unsaved changes" : "All changes saved"}
                  </span>
                  <button
                    type="button"
                    onClick={() => requestDeleteRole(activeRole)}
                    disabled={deletingRoleId === activeRole.role_id}
                    className={`inline-flex items-center gap-1.75 h-8 px-3.25 rounded-[7px] border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] font-sans text-[12.5px] font-semibold hover:bg-[#FBE3E8] hover:border-[#EFB9C4] ${deletingRoleId === activeRole.role_id ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
                  >
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"></path></svg>
                    {deletingRoleId === activeRole.role_id ? "Deleting…" : "Delete role"}
                  </button>
                  <button
                    type="button"
                    onClick={save}
                    disabled={!dirty || isAdmin || saving}
                    className={`inline-flex items-center gap-1.75 h-8 px-3.25 rounded-[7px] border-0 font-sans text-[12.5px] font-semibold text-white ${dirty && !isAdmin ? "bg-navy-deep cursor-pointer hover:brightness-110" : "bg-[#B9C2D2] cursor-not-allowed"}`}
                  >
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
                    Save permissions
                  </button>
                </div>
              </div>

              {/* Admin locked notice */}
              {isAdmin && (
                <div className="flex items-center gap-2.5 py-2.75 px-5 bg-surface-subtle border-b border-[#EEF0F5]">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#B4791A" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="flex-none"><rect x="3" y="11" width="18" height="10" rx="2"></rect><path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg>
                  <span className="text-[12.5px] text-[#7A6430]">Administrator always keeps every permission. It can&apos;t be edited.</span>
                </div>
              )}

              {/* Permission groups */}
              {PERMISSION_GROUPS.map((g) => {
                const keys = g.perms.map((p) => p[0]);
                const allOn = keys.every((k) => currentPerms.includes(k));
                return (
                  <div key={g.key} className="border-b border-[#F2F4F8] pt-3.5 px-5 pb-4">
                    <div className="flex items-center gap-3">
                      <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">{g.label}</span>
                      <button
                        type="button"
                        onClick={() => {
                          if (isAdmin) return;
                          const next = allOn
                            ? currentPerms.filter((k) => !keys.includes(k))
                            : [...new Set([...currentPerms, ...keys])];
                          setDraft(next);
                        }}
                        className={`ml-auto border-0 bg-transparent p-0 font-sans text-[12px] font-semibold ${isAdmin ? "text-[#A7AEBC] cursor-default" : "text-primary cursor-pointer hover:underline"}`}
                      >
                        {isAdmin ? "" : allOn ? "Clear all" : "Select all"}
                      </button>
                    </div>
                    <div className={`mt-2.5 grid gap-2 ${twoCol ? "grid-cols-2" : "grid-cols-1"}`}>
                      {g.perms.map(([key, label]) => {
                        const on = currentPerms.includes(key);
                        return (
                          <button
                            key={key}
                            type="button"
                            onClick={() => {
                              if (isAdmin) return;
                              setDraft(on ? currentPerms.filter((k) => k !== key) : [...currentPerms, key]);
                            }}
                            className={`text-left flex items-start gap-2.5 py-2.75 px-3 rounded-[9px] font-sans border ${on ? "border-[#C9D9F2] bg-[#F6F9FF]" : "border-[#E9EDF5] bg-surface"} ${isAdmin ? "cursor-not-allowed opacity-[0.72]" : "cursor-pointer opacity-100 hover:border-[#C9D5EC]"}`}
                          >
                            <span className={`w-4.25 h-4.25 flex-none mt-0.25 rounded-[5px] border-[1.5px] grid place-items-center ${on ? "border-primary bg-primary" : "border-[#CBD2DF] bg-surface"}`}>
                              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" className={on ? "opacity-100" : "opacity-0"}><path d="M20 6 9 17l-5-5"></path></svg>
                            </span>
                            <span className="min-w-0">
                              <span className="block text-[13px] font-semibold text-ink-strong">{label}</span>
                              <span className="block mt-0.5 font-mono text-[10.5px] text-ink-subtle">{key}</span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}

              {/* Bottom bar */}
              <div className="py-3.5 px-5 flex flex-wrap items-center gap-2.5">
                <span className="text-[12.5px] text-ink-faint">{currentPerms.length} of {ALL_KEYS.length} permissions granted to {activeRole.display_name}</span>
                {dirty && (
                  <button
                    type="button"
                    onClick={() => setDraft(null)}
                    className="ml-auto border border-line bg-surface h-7.5 px-3 rounded-md font-sans text-[12px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle hover:text-ink"
                  >
                    Reset changes
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div className="bg-surface border border-line rounded-xl py-12 px-5 text-center">
          <span className="inline-block w-8 h-8 border-[3px] border-line border-t-primary rounded-full animate-[spin_.8s_linear_infinite]" />
        </div>
      )}

      {/* New role modal */}
      {newOpen && (
        <div className="fixed inset-0 z-40 flex items-center justify-center p-6">
          <div onClick={() => setNewOpen(false)} className="absolute inset-0 bg-[rgba(10,22,48,.42)] backdrop-blur-[2px] animate-[fin_.18s_ease-out]" />
          <div className="relative w-[min(460px,100%)] bg-surface rounded-[14px] shadow-[0_26px_60px_rgba(12,23,48,.24)] flex flex-col overflow-hidden animate-[min_.22s_cubic-bezier(.16,1,.3,1)]">
            <div className="pt-5 px-5.5 pb-3.5 border-b border-[#EEF0F5] flex items-start gap-3.5">
              <div className="flex-1 min-w-0">
                <div className="font-display text-[17px] font-bold tracking-[-0.025em] text-ink-strong text-pretty">New role</div>
                <div className="mt-1 text-[12px] text-[#8A93A3]">Starts with no permissions — grant them after creating.</div>
              </div>
              <button type="button" onClick={() => setNewOpen(false)} className="grid place-items-center w-7.5 h-7.5 flex-none rounded-md border border-line bg-surface text-ink-faint cursor-pointer hover:bg-hover-subtle hover:text-ink">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
              </button>
            </div>
            <div className="pt-4.5 px-5.5 pb-5 flex flex-col gap-3.5">
              <label className="flex flex-col gap-1.5">
                <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Role id</span>
                <input value={newId} onChange={(e) => setNewId(e.target.value)} placeholder="counsellor" className="h-9.5 border border-line rounded-md px-3 py-0 font-mono text-[12.5px] text-ink bg-surface-subtle outline-none focus:border-primary" />
              </label>
              <label className="flex flex-col gap-1.5">
                <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Display name</span>
                <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Counsellor" className="h-9.5 border border-line rounded-md px-3 py-0 font-sans text-[13px] text-ink bg-surface-subtle outline-none focus:border-primary" />
              </label>
              <div className="flex justify-end gap-2 pt-0.5">
                <button type="button" onClick={() => setNewOpen(false)} className="h-8.5 px-3.25 rounded-[7px] border border-line bg-surface font-sans text-[12.5px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle">Cancel</button>
                <button type="button" onClick={createRole} disabled={creating} className={`h-8.5 px-3.75 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-primary ${creating ? "opacity-50" : "opacity-100"}`}>{creating ? "Creating…" : "Create role"}</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
