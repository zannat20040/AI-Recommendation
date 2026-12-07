"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError, api, CourseFormSchema, type CourseForm } from "@/lib/api";
import { PARAGRAPHS } from "@/components/courses/IntakeEditor";
import { Btn, Card, Field, Page, PageHeader, inputCls } from "@/components/courses/ui";

// One box per kind of information. Each box holds that information for ALL intakes together.
const BOXES: { key: string; label: string; hint?: string }[] = [
  { key: "intakes", label: "Intakes", hint: "Every intake of this course, e.g. September 2026, January 2027." },
  ...PARAGRAPHS.map((p) => ({ key: p.key, label: p.label, hint: p.hint })),
  { key: "required_documents", label: "Required documents" },
  { key: "scholarships", label: "Scholarships" },
];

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
  const [boxes, setBoxes] = useState<Record<string, string>>({});
  const [sourceUrl, setSourceUrl] = useState("");
  const [errors, setErrors] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);

  const set = (key: keyof CourseForm, value: string) => setForm((f) => ({ ...f, [key]: value }));

  async function create() {
    const parsed = CourseFormSchema.safeParse(form);
    const problems = parsed.success ? [] : parsed.error.issues.map((i) => i.message);
    const text = BOXES.filter((b) => (boxes[b.key] ?? "").trim())
      .map((b) => `${b.label}:\n${boxes[b.key].trim()}`)
      .join("\n\n");
    if (text.length < 30) problems.push("Fill in the intakes and at least one other box.");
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
      if (r.facts_error) toast.error(`Course saved, but the university requirement fields were NOT filled: ${r.facts_error}`);
      else if (r.facts_staged.length > 0) toast.success(`Waiting for your review (university requirements): ${r.facts_staged.join(", ")}`);
      else toast.info("No university requirement field changed (nothing new or lower than what is already set).");
      router.push(`/universities/${encodeURIComponent(uid)}/courses`);
    } catch (err) {
      setErrors([err instanceof ApiError ? err.message : "Could not create the course"]);
    } finally {
      setCreating(false);
    }
  }

  return (
    <Page>
      <PageHeader
        title="Add course manually"
        subtitle="Fill in the course, then write each kind of information once for all its intakes. The AI splits it intake by intake."
        back={{ href: `/universities/${encodeURIComponent(uid)}/courses`, label: "Back to courses" }}
      />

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

      <Card title="Intake information">
        <p className="text-xs text-ink-muted">
          Write each kind of information once, covering all intakes together. The AI separates it intake
          by intake, the same way it reads a website page. If the course already exists it is updated,
          not duplicated.
        </p>
        <div className="mt-3 space-y-4">
          {BOXES.map((b) => (
            <Field key={b.key} label={b.label} hint={b.hint}>
              <textarea
                rows={b.key === "intakes" ? 2 : 4}
                className={inputCls}
                value={boxes[b.key] ?? ""}
                onChange={(e) => setBoxes((v) => ({ ...v, [b.key]: e.target.value }))}
              />
            </Field>
          ))}
        </div>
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
    </Page>
  );
}
