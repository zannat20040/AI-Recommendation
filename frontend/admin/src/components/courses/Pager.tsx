"use client";

import { Btn } from "@/components/courses/ui";

export function pageCount(total: number, perPage: number): number {
  return Math.max(1, Math.ceil(total / perPage));
}

export function Pager({
  page,
  total,
  perPage,
  onPage,
}: {
  page: number;
  total: number;
  perPage: number;
  onPage: (page: number) => void;
}) {
  const pages = pageCount(total, perPage);
  if (total <= perPage) return null;
  const from = page * perPage + 1;
  const to = Math.min(total, (page + 1) * perPage);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3 text-xs text-ink-muted">
      <span>
        Showing {from}-{to} of {total}
      </span>
      <div className="flex items-center gap-2">
        <Btn disabled={page === 0} onClick={() => onPage(page - 1)}>Previous</Btn>
        <span>
          Page {page + 1} of {pages}
        </span>
        <Btn disabled={page >= pages - 1} onClick={() => onPage(page + 1)}>Next</Btn>
      </div>
    </div>
  );
}
