export function NewRoleModal({
  newId,
  onIdChange,
  newName,
  onNameChange,
  creating,
  onCancel,
  onCreate,
}: {
  newId: string;
  onIdChange: (value: string) => void;
  newName: string;
  onNameChange: (value: string) => void;
  creating: boolean;
  onCancel: () => void;
  onCreate: () => void;
}) {
  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center p-6">
      <div onClick={onCancel} className="absolute inset-0 bg-[rgba(10,22,48,.42)] backdrop-blur-[2px] animate-[fin_.18s_ease-out]" />
      <div className="relative w-[min(460px,100%)] bg-surface rounded-[14px] shadow-[0_26px_60px_rgba(12,23,48,.24)] flex flex-col overflow-hidden animate-[min_.22s_cubic-bezier(.16,1,.3,1)]">
        <div className="pt-5 px-5.5 pb-3.5 border-b border-[#EEF0F5] flex items-start gap-3.5">
          <div className="flex-1 min-w-0">
            <div className="font-display text-[17px] font-bold tracking-[-0.025em] text-ink-strong text-pretty">New role</div>
            <div className="mt-1 text-[12px] text-[#8A93A3]">Starts with no permissions — grant them after creating.</div>
          </div>
          <button type="button" onClick={onCancel} aria-label="Close" className="grid place-items-center w-7.5 h-7.5 flex-none rounded-md border border-line bg-surface text-ink-faint cursor-pointer hover:bg-hover-subtle hover:text-ink">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
          </button>
        </div>
        <div className="pt-4.5 px-5.5 pb-5 flex flex-col gap-3.5">
          <label className="flex flex-col gap-1.5">
            <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Role id</span>
            <input value={newId} onChange={(e) => onIdChange(e.target.value)} placeholder="counsellor" className="h-9.5 border border-line rounded-md px-3 py-0 font-mono text-[12.5px] text-ink bg-surface-subtle outline-none focus:border-primary" />
          </label>
          <label className="flex flex-col gap-1.5">
            <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-ink-subtle">Display name</span>
            <input value={newName} onChange={(e) => onNameChange(e.target.value)} placeholder="Counsellor" className="h-9.5 border border-line rounded-md px-3 py-0 font-sans text-[13px] text-ink bg-surface-subtle outline-none focus:border-primary" />
          </label>
          <div className="flex justify-end gap-2 pt-0.5">
            <button type="button" onClick={onCancel} className="h-8.5 px-3.25 rounded-[7px] border border-line bg-surface font-sans text-[12.5px] font-semibold text-ink-nav cursor-pointer hover:bg-hover-subtle">Cancel</button>
            <button type="button" onClick={onCreate} disabled={creating} className={`h-8.5 px-3.75 rounded-[7px] border-0 bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-primary ${creating ? "opacity-50" : "opacity-100"}`}>{creating ? "Creating…" : "Create role"}</button>
          </div>
        </div>
      </div>
    </div>
  );
}
