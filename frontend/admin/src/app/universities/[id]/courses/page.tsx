"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api, type CourseSummary } from "@/lib/api";
import { CourseSourcesPanel } from "@/components/courses/CourseSourcesPanel";
import { Btn, Card, Page, PageHeader, Pill } from "@/components/courses/ui";
import { SkeletonBlock } from "@/components/skeletons/Skeleton";

const PAGE_SIZE = 50;

export default function UniversityCoursesPage() {
  const params = useParams<{ id: string }>();
  const uid = decodeURIComponent(params.id);
  const [items, setItems] = useState<CourseSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const page = await api.listCourses(uid, q, PAGE_SIZE, offset);
      setItems(page.items);
      setTotal(page.total);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not load courses");
    } finally {
      setLoading(false);
    }
  }, [uid, q, offset]);

  useEffect(() => {
    const timer = setTimeout(() => void load(), 250);
    return () => clearTimeout(timer);
  }, [load]);

  return (
    <Page>
      <PageHeader
        title="Courses and intakes"
        back={{ href: `/universities/${encodeURIComponent(uid)}`, label: "Back to university" }}
        right={
          <Link
            href={`/universities/${encodeURIComponent(uid)}/courses/new`}
            className="rounded-badge bg-primary px-3.5 py-2 text-xs font-semibold text-white hover:bg-primary-hover"
          >
            Add course manually
          </Link>
        }
      />

      <CourseSourcesPanel uid={uid} onCatalogChanged={() => void load()} />

      <Card
        title={`Courses (${total})`}
        right={
          <input
            className="w-56 rounded-badge border border-line px-3 py-1.5 text-xs outline-none focus:shadow-focus-ring"
            placeholder="Search courses"
            value={q}
            onChange={(e) => { setOffset(0); setQ(e.target.value); }}
          />
        }
      >
        {loading ? (
          <div className="flex flex-col gap-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <SkeletonBlock key={i} className="h-12 w-full" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <p className="text-sm text-ink-muted">No courses yet. Find course pages above, or add one manually.</p>
        ) : (
          <ul className="divide-y divide-line">
            {items.map((c) => (
              <li key={c.id}>
                <Link
                  href={`/universities/${encodeURIComponent(uid)}/courses/${c.id}`}
                  className="flex flex-wrap items-center justify-between gap-2 py-3 hover:bg-hover-subtle"
                >
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-semibold text-ink-strong">{c.course_name}</span>
                    <span className="text-xs text-ink-muted">
                      {[c.degree_level, c.campus, c.study_mode, c.duration].filter(Boolean).join(" · ")}
                    </span>
                  </span>
                  <span className="flex items-center gap-2">
                    {c.needs_review && <Pill tone="amber">needs review</Pill>}
                    <Pill>{`${c.active_intake_count}/${c.intake_count} intakes active`}</Pill>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
        {total > PAGE_SIZE && (
          <div className="mt-3 flex items-center justify-between text-xs text-ink-muted">
            <Btn disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</Btn>
            <span>{offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}</span>
            <Btn disabled={offset + PAGE_SIZE >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</Btn>
          </div>
        )}
      </Card>
    </Page>
  );
}
