// Shared segmented-tabs style used across the admin panel (alumni's
// BatchTabsAndSearch originated this look) -- text label + faint count,
// bottom border on the row, and a 2px inset navy underline on the active
// tab. Generic over the tab key type so any page's own string-literal
// union works without re-typing this component per page.
export interface TabDef<K extends string> {
  key: K;
  label: string;
  count?: number;
}

export function TabsBar<K extends string>({
  tabs,
  activeTab,
  onTabChange,
  trailing,
}: {
  tabs: TabDef<K>[];
  activeTab: K;
  onTabChange: (key: K) => void;
  // Optional content pinned to the right of the row (a search box, a sort
  // control, etc.) -- alumni's own search input uses this same slot.
  trailing?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-4.5 border-b border-line">
      <div className="flex flex-wrap gap-4.5" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={activeTab === t.key}
            onClick={() => onTabChange(t.key)}
            className={`border-0 bg-transparent pb-2.75 font-sans text-[13px] cursor-pointer hover:text-[#101B33] ${
              activeTab === t.key
                ? "font-semibold text-ink-strong shadow-[inset_0_-2px_0_#17356E]"
                : "font-medium text-ink-faint shadow-none"
            }`}
          >
            {t.label}
            {t.count !== undefined && (
              <>
                {" "}
                <span className="text-[#A7AEBC] font-medium">{t.count}</span>
              </>
            )}
          </button>
        ))}
      </div>
      {/* Full width below sm (2026-10 real request: a sort/search control
          cramped into ml-auto's leftover space on a wrapped mobile row was
          unusably narrow) -- back to its normal inline-right placement
          from sm up, where there's room to spare. */}
      {trailing && <div className="w-full pb-1.75 sm:w-auto sm:ml-auto">{trailing}</div>}
    </div>
  );
}
