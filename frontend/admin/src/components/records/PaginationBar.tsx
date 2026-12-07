import { ADMIN_PAGE_SIZE } from "@/lib/pagination";

export function PaginationBar({
  currentPage,
  totalPages,
  filteredLength,
  sidebarOffsetClass,
  onPageChange,
}: {
  currentPage: number;
  totalPages: number;
  filteredLength: number;
  // Tailwind left-* class matching the sidebar's REAL current width (0 on
  // the mobile overlay, 70px icon-rail, 250px full) -- see the caller's own
  // sync effect, kept in lockstep with Sidebar.tsx's real breakpoints.
  sidebarOffsetClass: string;
  onPageChange: (page: number | ((p: number) => number)) => void;
}) {
  return (
    <div
      className={`fixed right-0 bottom-0 z-15 flex flex-wrap items-center gap-3 py-3 px-[clamp(16px,3vw,32px)] bg-white/92 backdrop-blur-[10px] border-t border-line ${sidebarOffsetClass}`}
    >
      <span className="text-[12.5px] text-ink-faint">
        Showing {Math.min((currentPage - 1) * ADMIN_PAGE_SIZE + 1, filteredLength)}–{Math.min(currentPage * ADMIN_PAGE_SIZE, filteredLength)} of {filteredLength} records
      </span>
      <div className="ml-auto flex items-center gap-1.5">
        <button type="button" title="Previous" aria-label="Previous page" disabled={currentPage <= 1}
          onClick={() => onPageChange((p) => Math.max(1, p - 1))}
          className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage > 1 ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m15 18-6-6 6-6"></path></svg>
        </button>
        {Array.from({ length: totalPages }, (_, i) => i + 1).map((n) => (
          <button key={n} type="button" onClick={() => onPageChange(n)}
            className={`min-w-7.5 h-7.5 px-2.25 rounded-md border font-sans text-[12.5px] font-semibold cursor-pointer hover:brightness-[.97] ${
              n === currentPage ? "border-navy-deep bg-navy-deep text-white" : "border-line bg-white text-ink-nav"
            }`}
          >{n}</button>
        ))}
        <button type="button" title="Next" aria-label="Next page" disabled={currentPage >= totalPages}
          onClick={() => onPageChange((p) => Math.min(totalPages, p + 1))}
          className={`grid place-items-center h-7.5 w-7.5 rounded-md border border-line bg-white hover:bg-[#F1F3F8] ${currentPage < totalPages ? "text-ink-nav cursor-pointer" : "text-[#C7CDD9] cursor-not-allowed"}`}
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m9 18 6-6-6-6"></path></svg>
        </button>
      </div>
    </div>
  );
}
