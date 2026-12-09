"use client";

import Link from "next/link";
import type { UniversityReview } from "@/lib/api";
import { Card, Pill } from "@/components/courses/ui";

export function ReviewList({ rows }: { rows: UniversityReview[] }) {
  return (
    <Card title="Review before publishing">
      <ul className="divide-y divide-line">
        {rows.map((u) => {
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
    </Card>
  );
}
