import type { AdminRole } from "@/lib/api";
import { groupPermissions } from "./permissionLabels";

export function PermissionsPanel({
  activeRole,
  isAdmin,
  currentPerms,
  allPermissions,
  dirty,
  saving,
  deletingRoleId,
  twoCol,
  onSave,
  onRequestDelete,
  onDraftChange,
}: {
  activeRole: AdminRole;
  isAdmin: boolean;
  currentPerms: string[];
  allPermissions: string[];
  dirty: boolean;
  saving: boolean;
  deletingRoleId: string | null;
  twoCol: boolean;
  onSave: () => void;
  onRequestDelete: () => void;
  onDraftChange: (next: string[] | null) => void;
}) {
  const permissionGroups = groupPermissions(allPermissions);
  // min-w-0 below sm, same reasoning as RoleList's own fix -- a hard 300px
  // floor plus the page's side padding could exceed a genuinely narrow
  // viewport, causing real horizontal overflow.
  return (
    <div className="min-w-0 w-full flex-[2_1_520px] sm:min-w-75 sm:w-auto bg-surface border border-line rounded-xl flex flex-col">
      {/* Panel header */}
      <div className="flex flex-wrap items-center gap-3 py-4 px-5 border-b border-[#EEF0F5]">
        <div className="flex-[1_1_200px] min-w-0">
          <div className="font-display text-[16px] font-bold tracking-[-0.025em] text-ink-strong">{activeRole.display_name}</div>
          <div className="mt-0.75 font-mono text-[11.5px] text-[#8A93A3]">{activeRole.role_id}</div>
        </div>
        {/* flex-wrap (2026-10 real request): status text + 2 buttons had no
            way to shrink below their own content width -- on a narrow
            panel (this card can go down to min-w-75) that forced real
            horizontal overflow on the whole card instead of wrapping. */}
        <div className="flex flex-wrap items-center gap-2">
          <span className={`text-[12px] whitespace-nowrap ${!isAdmin && dirty ? "text-[#B4791A]" : "text-ink-subtle"}`}>
            {isAdmin ? "" : dirty ? "Unsaved changes" : "All changes saved"}
          </span>
          <button
            type="button"
            onClick={onRequestDelete}
            disabled={deletingRoleId === activeRole.role_id}
            className={`inline-flex items-center gap-1.75 h-8 px-3.25 rounded-[7px] border border-[#F5D3DA] bg-[#FEF3F5] text-[#D6224A] font-sans text-[12.5px] font-semibold hover:bg-[#FBE3E8] hover:border-[#EFB9C4] ${deletingRoleId === activeRole.role_id ? "cursor-not-allowed opacity-60" : "cursor-pointer opacity-100"}`}
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18"></path><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"></path></svg>
            {deletingRoleId === activeRole.role_id ? "Deleting…" : "Delete role"}
          </button>
          <button
            type="button"
            onClick={onSave}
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
      {permissionGroups.map((g) => {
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
                  onDraftChange(next);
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
                      onDraftChange(on ? currentPerms.filter((k) => k !== key) : [...currentPerms, key]);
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
        <span className="text-[12.5px] text-ink-faint">{currentPerms.length} of {allPermissions.length} permissions granted to {activeRole.display_name}</span>
        {dirty && (
          <button
            type="button"
            onClick={() => onDraftChange(null)}
            className="ml-auto border border-line bg-surface h-7.5 px-3 rounded-md font-sans text-[12px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle hover:text-ink"
          >
            Reset changes
          </button>
        )}
      </div>
    </div>
  );
}
