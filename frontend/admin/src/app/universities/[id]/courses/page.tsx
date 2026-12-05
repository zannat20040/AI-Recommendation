"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, type CourseSummary } from "@/lib/api";
import { CourseSourcesPanel } from "@/components/courses/CourseSourcesPanel";
import { Btn, Card, Field, Pill, inputCls } from "@/components/courses/ui";

const PAGE_SIZE = 50;

export default function UniversityCoursesPage() {
  const params = useParams<{ id: string }>();
  const uid = decodeURIComponent(params.id);
  const [items, setItems] = useState<CourseSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [text, setText] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [creating, setCreating] = useState(false);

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

  async function create() {
    if (text.trim().length < 200) {
      setErrors(["Paste at least 200 characters of course information."]);
      return;
    }
    setErrors([]);
    setCreating(true);
    try {
      const r = await api.createFromText(uid, text, sourceUrl.trim() || null);
      if (r.message) {
        setErrors([r.message]);
        return;
      }
      toast.success(
        `${r.courses_created} course(s) created, ${r.intakes_created} intake(s) created, ${r.intakes_updated} updated. Review them, then cut over to make them live.`,
      );
      setText("");
      setSourceUrl("");
      setShowForm(false);
      await load();
    } catch (err) {
      setErrors([err instanceof ApiError ? err.message : "Could not create the course"]);
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <Link href={`/universities/${encodeURIComponent(uid)}`} className="text-xs text-ink-subtle hover:underline">
            ← Back to university
          </Link>
          <h1 className="text-xl font-semibold text-ink-strong">Courses and intakes</h1>
        </div>
        <Btn tone="primary" onClick={() => setShowForm((v) => !v)}>
          {showForm ? "Close" : "Add course manually"}
        </Btn>
      </div>

      <CourseSourcesPanel uid={uid} onCatalogChanged={() => void load()} />

      {showForm && (
        <Card title="Add course manually">
          <p className="text-xs text-ink-muted">
            Paste everything about the course in one go, all its intakes together. The AI reads it,
            separates the intakes and fills in the course, exactly like it does for a website page.
            If the course already exists it is updated, not duplicated.
          </p>
          <textarea
            rows={12}
            className={`${inputCls} mt-3`}
            placeholder="Course name, degree level, campus, study mode, duration, every intake (month and year), entry requirements, English requirement, fees, key dates, scholarships, accommodation…"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <input
            className={`${inputCls} mt-2`}
            placeholder="Page address (optional)"
            value={sourceUrl}
            onChange={(e) => setSourceUrl(e.target.value)}
          />
          {errors.map((e) => <p key={e} className="mt-2 text-xs text-status-red">{e}</p>)}
          <div className="mt-3">
            <Btn tone="primary" disabled={creating} onClick={() => void create()}>
              {creating ? "Reading…" : "Create from text"}
            </Btn>
          </div>
        </Card>
      )}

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
          <p className="text-sm text-ink-muted">Loading…</p>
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
    </div>
  );
}
