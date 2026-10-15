import { TabsBar } from "@/components/TabsBar";

export function BatchTabsAndSearch({
  tabs,
  activeTab,
  onTabChange,
  search,
  onSearchChange,
  myUploadsOnly,
  onMyUploadsOnlyChange,
}: {
  tabs: {
    key: "all" | "pending" | "stored" | "deleted" | "needs_retry";
    label: string;
    count: number;
  }[];
  activeTab: "all" | "pending" | "stored" | "deleted" | "needs_retry";
  onTabChange: (key: "all" | "pending" | "stored" | "deleted" | "needs_retry") => void;
  search: string;
  onSearchChange: (value: string) => void;
  myUploadsOnly: boolean;
  onMyUploadsOnlyChange: (value: boolean) => void;
}) {
  return (
    <TabsBar
      tabs={tabs}
      activeTab={activeTab}
      onTabChange={onTabChange}
      trailing={
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => onMyUploadsOnlyChange(!myUploadsOnly)}
            aria-pressed={myUploadsOnly}
            className={`h-6.5 rounded-full px-2.75 font-sans text-[12px] font-semibold whitespace-nowrap cursor-pointer ${
              myUploadsOnly
                ? "bg-primary text-white"
                : "bg-surface text-ink-nav hover:bg-hover-subtle"
            }`}
          >
            My uploads
          </button>
          <div className="relative min-w-50">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#9AA3B2" strokeWidth="2" strokeLinecap="round" className="absolute left-0 top-2"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>
            <input
              value={search}
              onChange={(e) => onSearchChange(e.target.value)}
              placeholder="Search batches"
              className="w-full h-6.5 border-0 border-b border-transparent bg-transparent pl-5.5 font-sans text-[13px] text-ink outline-none focus:border-b-[#E4E7EF]"
            />
          </div>
        </div>
      }
    />
  );
}
