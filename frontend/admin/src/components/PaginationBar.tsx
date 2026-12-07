import { IconChevronLeft, IconChevronRight } from "@/components/icons";

export function PaginationBar({
  page,
  pageSize,
  total,
  totalPages,
  onPageChange,
}: {
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
  onPageChange: (page: number | ((p: number) => number)) => void;
}) {
  const pageFrom = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const pageTo = Math.min(page * pageSize, total);
  const pageNumbers = Array.from({ length: totalPages }, (_, i) => i + 1).filter(
    (n) => n === 1 || n === totalPages || Math.abs(n - page) <= 2,
  );
  return (
    <div className="sticky bottom-0 z-7 bg-white/90 backdrop-blur-[10px] border-t border-line px-[clamp(16px,3vw,32px)] min-h-14 flex flex-wrap items-center justify-between gap-3 mt-auto">
      <div className="text-[12.5px] text-ink-faint whitespace-nowrap py-2">
        Showing{" "}
        <span className="font-mono font-semibold text-ink">
          {pageFrom}–{pageTo}
        </span>{" "}
        of{" "}
        <span className="font-mono font-semibold text-ink">
          {total}
        </span>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-1.5 py-2">
        <button
          type="button"
          onClick={() => onPageChange((p) => Math.max(1, p - 1))}
          disabled={page <= 1}
          className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
        >
          <IconChevronLeft className="h-3.25 w-3.25" />
          Previous
        </button>
        {pageNumbers.map((n, i) => (
          <span key={n} className="flex items-center gap-1.5">
            {i > 0 && n - pageNumbers[i - 1] > 1 && (
              <span className="px-1 text-xs text-ink-subtle">…</span>
            )}
            <button
              type="button"
              onClick={() => onPageChange(n)}
              aria-current={n === page ? "page" : undefined}
              className={`flex h-8 min-w-8 items-center justify-center rounded-[7px] border font-mono text-xs font-semibold ${
                n === page
                  ? "border-primary bg-primary text-white"
                  : "border-line bg-surface text-ink-nav hover:bg-hover-subtle"
              }`}
            >
              {n}
            </button>
          </span>
        ))}
        <button
          type="button"
          onClick={() => onPageChange((p) => Math.min(totalPages, p + 1))}
          disabled={page >= totalPages}
          className="flex h-8 items-center gap-1.5 rounded-[7px] border border-line bg-surface px-2.75 text-xs font-semibold text-ink-nav outline-none hover:bg-hover-subtle disabled:cursor-not-allowed disabled:text-ink-subtle disabled:hover:bg-surface"
        >
          Next
          <IconChevronRight className="h-3.25 w-3.25" />
        </button>
      </div>
    </div>
  );
}
