"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError, api, CourseFormSchema, type CourseForm } from "@/lib/api";
import { Btn, Card, Field, inputCls } from "@/components/courses/ui";

export default function NewCoursePage() {
  const params = useParams<{ id: string }>();
  const uid = decodeURIComponent(params.id);
  const router = useRouter();
  const [form, setForm] = useState<CourseForm>({
    course_name: "",
    degree_level: "",
    campus: "",
    study_mode: "",
    duration: "",
  });
  const [text, setText] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [errors, setErrors] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);

  const set = (key: keyof CourseForm, value: string) => setForm((f) => ({ ...f, [key]: value }));

  async function create() {
    const parsed = CourseFormSchema.safeParse(form);
    const problems = parsed.success ? [] : parsed.error.issues.map((i) => i.message);
    if (text.trim().length < 100) problems.push("Paste at least 100 characters of intake information.");
    if (!parsed.success || problems.length > 0) {
      setErrors(problems);
      return;
    }
    setErrors([]);
    setCreating(true);
    try {
      const r = await api.createFromText(uid, { ...parsed.data, text, source_url: sourceUrl.trim() || null });
      if (r.message) {
        setErrors([r.message]);
        return;
      }
      toast.success(
        `${r.courses_created} course(s) created, ${r.intakes_created} intake(s) created, ${r.intakes_updated} updated. Review them, then cut over to make them live.`,
      );
      router.push(`/universities/${encodeURIComponent(uid)}/courses`);
    } catch (err) {
      setErrors([err instanceof ApiError ? err.message : "Could not create the course"]);
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="mx-auto max-w-3xl space-y-5 p-6">
      <div>
        <Link href={`/universities/${encodeURIComponent(uid)}/courses`} className="text-xs text-ink-subtle hover:underline">
          ← Back to courses
        </Link>
        <h1 className="text-xl font-semibold text-ink-strong">Add course manually</h1>
      </div>

      <Card title="Course information">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Course name">
            <input className={inputCls} value={form.course_name} onChange={(e) => set("course_name", e.target.value)} />
          </Field>
          <Field label="Degree level">
            <input className={inputCls} placeholder="Undergraduate, Postgraduate…" value={form.degree_level} onChange={(e) => set("degree_level", e.target.value)} />
          </Field>
          <Field label="Campus">
            <input className={inputCls} value={form.campus} onChange={(e) => set("campus", e.target.value)} />
          </Field>
          <Field label="Study mode">
            <input className={inputCls} placeholder="Full-time, Part-time…" value={form.study_mode} onChange={(e) => set("study_mode", e.target.value)} />
          </Field>
          <Field label="Duration">
            <input className={inputCls} value={form.duration} onChange={(e) => set("duration", e.target.value)} />
          </Field>
        </div>
      </Card>

      <Card title="All intakes, pasted together">
        <p className="text-xs text-ink-muted">
          Paste everything about every intake in one go: requirements, English, fees, key dates,
          scholarships, accommodation. The AI separates it intake by intake, the same way it reads a
          website page. If the course already exists it is updated, not duplicated.
        </p>
        <textarea rows={16} className={`${inputCls} mt-3`} value={text} onChange={(e) => setText(e.target.value)} />
        <input
          className={`${inputCls} mt-2`}
          placeholder="Page address (optional)"
          value={sourceUrl}
          onChange={(e) => setSourceUrl(e.target.value)}
        />
        {errors.map((e) => <p key={e} className="mt-2 text-xs text-status-red">{e}</p>)}
        <div className="mt-3">
          <Btn tone="primary" disabled={creating} onClick={() => void create()}>
            {creating ? "Reading…" : "Create course"}
          </Btn>
        </div>
      </Card>
    </div>
  );
}
