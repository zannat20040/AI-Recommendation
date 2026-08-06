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

const ROLE_ACCENTS = ["#17356E", "#0D9488", "#7C3AED", "#DB2777", "#C2810B", "#0E7490"];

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
    <div
      style={{
        width: "100%", maxWidth: "1180px", margin: "0 auto",
        padding: "clamp(22px, 3vw, 36px) clamp(16px, 3vw, 32px) 96px",
        display: "flex", flexDirection: "column", gap: "22px",
      }}
    >
      {/* Header */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "flex-start", gap: "16px" }}>
        <div style={{ flex: "1 1 340px", minWidth: "260px" }}>
          <h1 style={{ margin: 0, fontFamily: "var(--font-display)", fontSize: "clamp(23px, 3vw, 28px)", fontWeight: 700, letterSpacing: "-0.035em", color: "#0C1730", lineHeight: 1.15 }}>Access control</h1>
          <p style={{ margin: "6px 0 0", fontSize: "13.5px", color: "#6B7688", maxWidth: "62ch", textWrap: "pretty" }}>
            Roles decide what each teammate can see and change. Pick a role on the left, then grant only the permissions that role genuinely needs.
          </p>
        </div>
        <button
          type="button"
          onClick={() => { setNewOpen(true); setNewId(""); setNewName(""); }}
          style={{ flex: "0 0 auto", display: "inline-flex", alignItems: "center", gap: "8px", height: "36px", padding: "0 14px", borderRadius: "7px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, whiteSpace: "nowrap", cursor: "pointer" }}
          className="hover:bg-[#17356E]"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 5v14"></path><path d="M5 12h14"></path></svg>
          New role
        </button>
      </div>

      {banner && (
        <div
          style={{
            display: "flex", alignItems: "flex-start", gap: "10px", borderRadius: "12px",
            border: `1px solid ${banner.type === "success" ? "rgba(13,148,136,.30)" : "rgba(225,29,72,.30)"}`,
            padding: "14px 16px", background: banner.type === "success" ? "rgba(13,148,136,.10)" : "rgba(225,29,72,.10)",
            color: banner.type === "success" ? "#0F766E" : "#9F1239", fontSize: "13px", fontWeight: 600,
          }}
        >
          {banner.message}
        </div>
      )}

      {roles ? (
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "flex-start", gap: "20px" }}>
          {/* Left: role list */}
          <div style={{ flex: "1 1 260px", minWidth: "250px", display: "flex", flexDirection: "column", gap: "8px" }}>
            <div style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2", padding: "0 2px 2px" }}>Roles</div>
            {roles.map((r, i) => {
              const isActive = r.role_id === activeRoleId;
              const accent = ROLE_ACCENTS[i % ROLE_ACCENTS.length];
              const perms = (isActive && draft ? draft : r.permission_keys).length;
              return (
                <button
                  key={r.role_id}
                  type="button"
                  onClick={() => { setActiveRoleId(r.role_id); setDraft(null); }}
                  style={{
                    textAlign: "left", display: "flex", alignItems: "center", gap: "12px",
                    width: "100%", padding: "12px 14px", borderRadius: "10px",
                    border: `1px solid ${isActive ? "#C0D0EC" : "#E4E7EF"}`,
                    background: isActive ? "#EEF2FB" : "#fff",
                    boxShadow: isActive ? "0 1px 0 rgba(23,53,110,.04)" : "none",
                    cursor: "pointer", fontFamily: "var(--font-sans)",
                  }}
                  className="hover:border-[#C9D5EC]"
                >
                  <div style={{ width: "32px", height: "32px", flex: "0 0 auto", borderRadius: "8px", background: isActive ? accent : "#F1F3F8", color: isActive ? "#fff" : "#7D8799", display: "grid", placeItems: "center" }}>
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3 4 6v6c0 5 3.4 8.4 8 9 4.6-.6 8-4 8-9V6Z"></path></svg>
                  </div>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: "13.5px", fontWeight: 600, color: "#0C1730", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{r.display_name}</div>
                    <div style={{ marginTop: "2px", fontFamily: "var(--font-mono)", fontSize: "11px", color: "#8A93A3", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{r.role_id}</div>
                  </div>
                  <div style={{ flex: "0 0 auto", textAlign: "right" }}>
                    <div style={{ fontSize: "12px", fontWeight: 600, color: "#4A5567" }}>{perms}/{ALL_KEYS.length}</div>
                    <div style={{ marginTop: "2px", fontSize: "11px", color: "#9AA3B2" }}>grants</div>
                  </div>
                </button>
              );
            })}
          </div>

          {/* Right: permissions panel */}
          {activeRole && (
            <div style={{ flex: "2 1 520px", minWidth: "300px", background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", display: "flex", flexDirection: "column" }}>
              {/* Panel header */}
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "12px", padding: "16px 20px", borderBottom: "1px solid #EEF0F5" }}>
                <div style={{ flex: "1 1 200px", minWidth: 0 }}>
                  <div style={{ fontFamily: "var(--font-display)", fontSize: "16px", fontWeight: 700, letterSpacing: "-0.025em", color: "#0C1730" }}>{activeRole.display_name}</div>
                  <div style={{ marginTop: "3px", fontFamily: "var(--font-mono)", fontSize: "11.5px", color: "#8A93A3" }}>{activeRole.role_id}</div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <span style={{ fontSize: "12px", color: isAdmin ? "#9AA3B2" : dirty ? "#B4791A" : "#9AA3B2", whiteSpace: "nowrap" }}>
                    {isAdmin ? "" : dirty ? "Unsaved changes" : "All changes saved"}
                  </span>
                  <button
                    type="button"
                    onClick={() => requestDeleteRole(activeRole)}
                    disabled={deletingRoleId === activeRole.role_id}
                    style={{
                      display: "inline-flex", alignItems: "center", gap: "7px", height: "32px", padding: "0 13px",
                      borderRadius: "7px", border: "1px solid #F5D3DA", background: "#FEF3F5", color: "#D6224A",
                      fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600,
                      cursor: deletingRoleId === activeRole.role_id ? "not-allowed" : "pointer",
                      opacity: deletingRoleId === activeRole.role_id ? 0.6 : 1,
                    }}
                    className="hover:bg-[#FBE3E8] hover:border-[#EFB9C4]"
                  >
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"></path></svg>
                    {deletingRoleId === activeRole.role_id ? "Deleting…" : "Delete role"}
                  </button>
                  <button
                    type="button"
                    onClick={save}
                    disabled={!dirty || isAdmin || saving}
                    style={{
                      display: "inline-flex", alignItems: "center", gap: "7px", height: "32px", padding: "0 13px",
                      borderRadius: "7px", border: 0,
                      background: dirty && !isAdmin ? "#0F2450" : "#B9C2D2", color: "#fff",
                      fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600,
                      cursor: dirty && !isAdmin ? "pointer" : "not-allowed",
                    }}
                    className={dirty && !isAdmin ? "hover:brightness-110" : ""}
                  >
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"></path></svg>
                    Save permissions
                  </button>
                </div>
              </div>

              {/* Admin locked notice */}
              {isAdmin && (
                <div style={{ display: "flex", alignItems: "center", gap: "10px", padding: "11px 20px", background: "#FBFCFE", borderBottom: "1px solid #EEF0F5" }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#B4791A" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flex: "0 0 auto" }}><rect x="3" y="11" width="18" height="10" rx="2"></rect><path d="M7 11V7a5 5 0 0 1 10 0v4"></path></svg>
                  <span style={{ fontSize: "12.5px", color: "#7A6430" }}>Administrator always keeps every permission. It can&apos;t be edited.</span>
                </div>
              )}

              {/* Permission groups */}
              {PERMISSION_GROUPS.map((g) => {
                const keys = g.perms.map((p) => p[0]);
                const allOn = keys.every((k) => currentPerms.includes(k));
                return (
                  <div key={g.key} style={{ borderBottom: "1px solid #F2F4F8", padding: "14px 20px 16px" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
                      <span style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>{g.label}</span>
                      <button
                        type="button"
                        onClick={() => {
                          if (isAdmin) return;
                          const next = allOn
                            ? currentPerms.filter((k) => !keys.includes(k))
                            : [...new Set([...currentPerms, ...keys])];
                          setDraft(next);
                        }}
                        style={{ marginLeft: "auto", border: 0, background: "transparent", padding: 0, fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, color: isAdmin ? "#A7AEBC" : "#17356E", cursor: isAdmin ? "default" : "pointer" }}
                        className={isAdmin ? "" : "hover:underline"}
                      >
                        {isAdmin ? "" : allOn ? "Clear all" : "Select all"}
                      </button>
                    </div>
                    <div style={{ marginTop: "10px", display: "grid", gridTemplateColumns: twoCol ? "repeat(2, minmax(0, 1fr))" : "minmax(0, 1fr)", gap: "8px" }}>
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
                            style={{
                              textAlign: "left", display: "flex", alignItems: "flex-start", gap: "10px",
                              padding: "11px 12px", borderRadius: "9px",
                              border: `1px solid ${on ? "#C9D9F2" : "#E9EDF5"}`,
                              background: on ? "#F6F9FF" : "#fff",
                              cursor: isAdmin ? "not-allowed" : "pointer",
                              fontFamily: "var(--font-sans)", opacity: isAdmin ? 0.72 : 1,
                            }}
                            className={isAdmin ? "" : "hover:border-[#C9D5EC]"}
                          >
                            <span style={{ width: "17px", height: "17px", flex: "0 0 auto", marginTop: "1px", borderRadius: "5px", border: `1.5px solid ${on ? "#17356E" : "#CBD2DF"}`, background: on ? "#17356E" : "#fff", display: "grid", placeItems: "center" }}>
                              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="#fff" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" style={{ opacity: on ? 1 : 0 }}><path d="M20 6 9 17l-5-5"></path></svg>
                            </span>
                            <span style={{ minWidth: 0 }}>
                              <span style={{ display: "block", fontSize: "13px", fontWeight: 600, color: "#0C1730" }}>{label}</span>
                              <span style={{ display: "block", marginTop: "2px", fontFamily: "var(--font-mono)", fontSize: "10.5px", color: "#9AA3B2" }}>{key}</span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}

              {/* Bottom bar */}
              <div style={{ padding: "14px 20px", display: "flex", flexWrap: "wrap", alignItems: "center", gap: "10px" }}>
                <span style={{ fontSize: "12.5px", color: "#7D8799" }}>{currentPerms.length} of {ALL_KEYS.length} permissions granted to {activeRole.display_name}</span>
                {dirty && (
                  <button
                    type="button"
                    onClick={() => setDraft(null)}
                    style={{ marginLeft: "auto", border: "1px solid #E4E7EF", background: "#fff", height: "30px", padding: "0 12px", borderRadius: "6px", fontFamily: "var(--font-sans)", fontSize: "12px", fontWeight: 600, color: "#4A5567", cursor: "pointer" }}
                    className="hover:bg-[#F1F3F8] hover:text-[#101B33]"
                  >
                    Reset changes
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      ) : (
        <div style={{ background: "#fff", border: "1px solid #E4E7EF", borderRadius: "12px", padding: "48px 20px", textAlign: "center" }}>
          <span style={{ display: "inline-block", width: "32px", height: "32px", border: "3px solid #E4E7EF", borderTopColor: "#17356E", borderRadius: "50%", animation: "spin .8s linear infinite" }} />
        </div>
      )}

      {/* New role modal */}
      {newOpen && (
        <div style={{ position: "fixed", inset: 0, zIndex: 40, display: "flex", alignItems: "center", justifyContent: "center", padding: "24px" }}>
          <div onClick={() => setNewOpen(false)} style={{ position: "absolute", inset: 0, background: "rgba(10,22,48,.42)", backdropFilter: "blur(2px)", animation: "fin .18s ease-out" }} />
          <div style={{ position: "relative", width: "min(460px, 100%)", background: "#fff", borderRadius: "14px", boxShadow: "0 26px 60px rgba(12,23,48,.24)", display: "flex", flexDirection: "column", overflow: "hidden", animation: "min .22s cubic-bezier(.16,1,.3,1)" }}>
            <div style={{ padding: "20px 22px 14px", borderBottom: "1px solid #EEF0F5", display: "flex", alignItems: "flex-start", gap: "14px" }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontFamily: "var(--font-display)", fontSize: "17px", fontWeight: 700, letterSpacing: "-0.025em", color: "#0C1730", textWrap: "pretty" }}>New role</div>
                <div style={{ marginTop: "4px", fontSize: "12px", color: "#8A93A3" }}>Starts with no permissions — grant them after creating.</div>
              </div>
              <button type="button" onClick={() => setNewOpen(false)} style={{ display: "grid", placeItems: "center", width: "30px", height: "30px", flex: "0 0 auto", borderRadius: "6px", border: "1px solid #E4E7EF", background: "#fff", color: "#7D8799", cursor: "pointer" }} className="hover:bg-[#F1F3F8] hover:text-[#101B33]">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
              </button>
            </div>
            <div style={{ padding: "18px 22px 20px", display: "flex", flexDirection: "column", gap: "14px" }}>
              <label style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                <span style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Role id</span>
                <input value={newId} onChange={(e) => setNewId(e.target.value)} placeholder="counsellor" style={{ height: "38px", border: "1px solid #E4E7EF", borderRadius: "6px", padding: "0 12px", fontFamily: "var(--font-mono)", fontSize: "12.5px", color: "#101B33", background: "#FBFCFE", outline: "none" }} className="focus:border-[#17356E]" />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                <span style={{ fontSize: "10.5px", fontWeight: 600, letterSpacing: "0.09em", textTransform: "uppercase", color: "#9AA3B2" }}>Display name</span>
                <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Counsellor" style={{ height: "38px", border: "1px solid #E4E7EF", borderRadius: "6px", padding: "0 12px", fontFamily: "var(--font-sans)", fontSize: "13px", color: "#101B33", background: "#FBFCFE", outline: "none" }} className="focus:border-[#17356E]" />
              </label>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: "8px", paddingTop: "2px" }}>
                <button type="button" onClick={() => setNewOpen(false)} style={{ height: "34px", padding: "0 13px", borderRadius: "7px", border: "1px solid #E4E7EF", background: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, color: "#4A5567", cursor: "pointer" }} className="hover:bg-[#F1F3F8]">Cancel</button>
                <button type="button" onClick={createRole} disabled={creating} style={{ height: "34px", padding: "0 15px", borderRadius: "7px", border: 0, background: "#0F2450", color: "#fff", fontFamily: "var(--font-sans)", fontSize: "12.5px", fontWeight: 600, cursor: "pointer", opacity: creating ? 0.5 : 1 }} className="hover:bg-[#17356E]">{creating ? "Creating…" : "Create role"}</button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
