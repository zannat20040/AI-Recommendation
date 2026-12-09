"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { UniversityReview } from "@/lib/api";
import { Pager } from "@/components/courses/Pager";
import { Card, Pill, inputCls } from "@/components/courses/ui";

const PER_PAGE = 5;

export function ReviewList({ rows }: { rows: UniversityReview[] }) {
  const [query, setQuery] = useState("");
  const [onlyToCheck, setOnlyToCheck] = useState(false);
  const [page, setPage] = useState(0);
  const shown = rows.filter(
    (u) =>
      u.university_name.toLowerCase().includes(query.trim().toLowerCase()) &&
      (!onlyToCheck || u.intakes.length > 0 || u.notes.length > 0 || u.unattached.length > 0 || u.pending_requirements > 0),
  );
  useEffect(() => setPage(0), [query, onlyToCheck]);
  const toCheck = rows.reduce((t, u) => t + u.intakes.length, 0);
  return (
    <Card title={`Review before publishing (${rows.length} universities, ${toCheck} intakes to check)`}>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <input className={`${inputCls} max-w-xs`} placeholder="Search a university" value={query} onChange={(e) => setQuery(e.target.value)} />
        <label className="flex items-center gap-2 text-xs text-ink-muted">
          <input type="checkbox" checked={onlyToCheck} onChange={(e) => setOnlyToCheck(e.target.checked)} />
          Only universities with something to check
        </label>
      </div>
      {shown.length === 0 && <p className="text-sm text-ink-muted">Nothing matches.</p>}
      <ul className="divide-y divide-line">
        {shown.slice(page * PER_PAGE, (page + 1) * PER_PAGE).map((u) => {
          const base = `/universities/${encodeURIComponent(u.master_university_id)}`;
          return (
            <li key={u.master_university_id} className="py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Link href={base} className="text-sm font-semibold text-ink-strong hover:underline">
                  {u.university_name}
                </Link>
                <div className="flex items-center gap-2">
                  {u.ready > 0 && <Pill tone="green">{u.ready} complete</Pill>}
                  {u.intakes.length > 0 && <Pill tone="amber">{u.intakes.length} to check</Pill>}
                </div>
              </div>

              {u.notes.map((note) => (
                <p key={note} className="mt-1 text-xs text-status-red">{note}</p>
              ))}
              {u.pending_requirements > 0 && (
                <Link href={base} className="mt-1 block text-xs font-semibold text-status-amber hover:underline">
                  {u.pending_requirements} university requirement value(s) waiting for your decision
                </Link>
              )}

              {u.intakes.length > 0 && (
                <ul className="mt-2 max-h-96 space-y-2 overflow-y-auto rounded-badge border border-line p-2">
                  {u.intakes.map((i) => (
                    <li key={i.intake_id} className="text-xs">
                      <Link href={`${base}/courses/${i.course_id}`} className="font-semibold text-ink-strong underline">
                        {i.course_name} ({i.degree_level})
                      </Link>
                      <ul className="ml-4 list-disc text-ink-muted">
                        {i.notes.map((n) => (
                          <li key={n}>{n}</li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ul>
              )}

              {u.unattached.length > 0 && (
                <div className="mt-2 rounded-badge border border-line p-2">
                  <p className="text-xs font-semibold text-ink-strong">
                    Not added to any course (the page names a course that could not be matched)
                  </p>
                  <ul className="mt-1 space-y-1">
                    {u.unattached.map((f) => (
                      <li key={`${f.url}-${f.field}-${f.text}`} className="text-xs text-ink-muted">
                        {f.field}: {f.text}{" "}
                        <a href={f.url} target="_blank" rel="noreferrer" className="underline">source page</a>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <Pager page={page} total={shown.length} perPage={PER_PAGE} onPage={setPage} />
    </Card>
  );
}
