import type { AdminRole } from "@/lib/api";

const ROLE_ACCENT_CLASSES = ["bg-primary", "bg-brand", "bg-[#7C3AED]", "bg-[#DB2777]", "bg-[#C2810B]", "bg-[#0E7490]"];

export function RoleList({
  roles,
  activeRoleId,
  draft,
  allPermissions,
  onSelectRole,
}: {
  roles: AdminRole[];
  activeRoleId: string | null;
  draft: string[] | null;
  allPermissions: string[];
  onSelectRole: (roleId: string) => void;
}) {
  // min-w-0 below sm (2026-10 real request): a hard 250px floor plus the
  // page's own side padding could exceed a genuinely narrow viewport (e.g.
  // 320px), causing real horizontal overflow -- the fixed floor only
  // applies once there's actually room for it.
  return (
    <div className="min-w-0 w-full flex-[1_1_260px] sm:min-w-62.5 sm:w-auto flex flex-col gap-2">
      <div className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle px-0.5 pb-0.5">Roles</div>
      {roles.map((r, i) => {
        const isActive = r.role_id === activeRoleId;
        const accentClass = ROLE_ACCENT_CLASSES[i % ROLE_ACCENT_CLASSES.length];
        const perms = (isActive && draft ? draft : r.permission_keys).length;
        return (
          <button
            key={r.role_id}
            type="button"
            onClick={() => onSelectRole(r.role_id)}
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
              <div className="text-[12px] font-semibold text-ink-nav">{perms}/{allPermissions.length}</div>
              <div className="mt-0.5 text-[11px] text-ink-subtle">grants</div>
            </div>
          </button>
        );
      })}
    </div>
  );
}
