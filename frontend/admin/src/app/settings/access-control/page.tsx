"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type AdminRole, type AdminUser } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { RoleList } from "@/components/access-control/RoleList";
import { PermissionsPanel } from "@/components/access-control/PermissionsPanel";
import { NewRoleModal } from "@/components/access-control/NewRoleModal";
import { SkeletonBlock } from "@/components/skeletons/Skeleton";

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

  useEffect(() => {
    function sync() { setTwoCol(window.innerWidth >= 760); }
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

      {roles && allPermissions ? (
        <div className="flex flex-wrap items-start gap-5">
          <RoleList
            roles={roles}
            activeRoleId={activeRoleId}
            draft={draft}
            allPermissions={allPermissions}
            onSelectRole={(roleId) => { setActiveRoleId(roleId); setDraft(null); }}
          />

          {activeRole && (
            <PermissionsPanel
              activeRole={activeRole}
              isAdmin={isAdmin}
              currentPerms={currentPerms}
              allPermissions={allPermissions}
              dirty={dirty}
              saving={saving}
              deletingRoleId={deletingRoleId}
              twoCol={twoCol}
              onSave={save}
              onRequestDelete={() => requestDeleteRole(activeRole)}
              onDraftChange={setDraft}
            />
          )}
        </div>
      ) : (
        <div className="flex flex-wrap items-start gap-5">
          <div className="min-w-60 w-full sm:w-70 flex flex-col gap-2">
            {Array.from({ length: 5 }).map((_, i) => (
              <SkeletonBlock key={i} className="h-11 w-full rounded-xl" />
            ))}
          </div>
          <div className="min-w-0 w-full flex-1 sm:min-w-70 sm:w-auto bg-white border border-line rounded-xl p-5 flex flex-col gap-3">
            <SkeletonBlock className="h-4 w-32" />
            {Array.from({ length: 6 }).map((_, i) => (
              <SkeletonBlock key={i} className="h-8 w-full rounded-md" />
            ))}
          </div>
        </div>
      )}

      {newOpen && (
        <NewRoleModal
          newId={newId}
          onIdChange={setNewId}
          newName={newName}
          onNameChange={setNewName}
          creating={creating}
          onCancel={() => setNewOpen(false)}
          onCreate={createRole}
        />
      )}
    </div>
  );
}
