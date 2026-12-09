"use client";

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError, api, CourseFormSchema, INTAKE_TERMS, MONTH_NAMES, type Course, type Intake } from "@/lib/api";
import { IntakeEditor } from "@/components/courses/IntakeEditor";
import { Btn, Card, Field, Page, PageHeader, Pill, inputCls } from "@/components/courses/ui";
import { CoursesPageSkeleton } from "@/components/skeletons/Skeleton";

export default function CourseDetailPage() {
  const params = useParams<{ id: string; courseId: string }>();
  const uid = decodeURIComponent(params.id);
  const courseId = Number(params.courseId);
  const [course, setCourse] = useState<Course | null>(null);
  const [intakes, setIntakes] = useState<Intake[]>([]);
  const [form, setForm] = useState({ course_name: "", degree_level: "", campus: "", study_mode: "", duration: "" });
  const [errors, setErrors] = useState<string[]>([]);
  const [start, setStart] = useState("m:10");
  const [year, setYear] = useState(new Date().getFullYear() + 1);

  const load = useCallback(async () => {
    try {
      const detail = await api.getCourse(uid, courseId);
      setCourse(detail.course);
      setIntakes(detail.intakes);
      const { course_name, degree_level, campus, study_mode, duration } = detail.course;
      setForm({ course_name, degree_level, campus, study_mode, duration });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not load the course");
    }
  }, [uid, courseId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function saveCourse() {
    const parsed = CourseFormSchema.safeParse(form);
    if (!parsed.success) {
      setErrors(parsed.error.issues.map((i) => i.message));
      return;
    }
    setErrors([]);
    try {
      await api.updateCourse(uid, courseId, parsed.data);
      toast.success("Course saved");
      await load();
    } catch (err) {
      setErrors([err instanceof ApiError ? err.message : "Could not save"]);
    }
  }

  async function addIntake() {
    try {
      const [kind, value] = start.split(":");
      await api.createIntake(uid, courseId, kind === "m" ? { month: Number(value) } : { term: value }, year);
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Could not add the intake");
    }
  }

  if (!course) return <CoursesPageSkeleton />;

  return (
    <Page>
      <PageHeader
        title={course.course_name}
        back={{ href: `/universities/${encodeURIComponent(uid)}/courses`, label: "Back to courses" }}
        right={course.needs_review ? <Pill tone="amber">created by AI, please review</Pill> : undefined}
      />

      <Card title="Course details (same for every intake)">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Course name"><input className={inputCls} value={form.course_name} onChange={(e) => setForm({ ...form, course_name: e.target.value })} /></Field>
          <Field label="Degree level"><input className={inputCls} value={form.degree_level} onChange={(e) => setForm({ ...form, degree_level: e.target.value })} /></Field>
          <Field label="Campus"><input className={inputCls} value={form.campus} onChange={(e) => setForm({ ...form, campus: e.target.value })} /></Field>
          <Field label="Study mode"><input className={inputCls} value={form.study_mode} onChange={(e) => setForm({ ...form, study_mode: e.target.value })} /></Field>
          <Field label="Duration"><input className={inputCls} value={form.duration} onChange={(e) => setForm({ ...form, duration: e.target.value })} /></Field>
        </div>
        {errors.map((e) => <p key={e} className="mt-2 text-xs text-status-red">{e}</p>)}
        <div className="mt-3"><Btn tone="primary" onClick={() => void saveCourse()}>Save course</Btn></div>
      </Card>

      {intakes.map((intake) => (
        <IntakeEditor key={`${intake.id}-${intake.updated_at}`} uid={uid} courseId={courseId} intake={intake} onChanged={() => void load()} />
      ))}

      <Card title="Add an intake">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Month or term">
            <select className={inputCls} value={start} onChange={(e) => setStart(e.target.value)}>
              <optgroup label="Month">
                {MONTH_NAMES.map((m, i) => <option key={m} value={`m:${i + 1}`}>{m}</option>)}
              </optgroup>
              <optgroup label="Term">
                {INTAKE_TERMS.map((t) => <option key={t} value={`t:${t}`}>{t.charAt(0).toUpperCase() + t.slice(1)}</option>)}
              </optgroup>
            </select>
          </Field>
          <Field label="Year">
            <input type="number" min={2000} max={2100} className={inputCls} value={year} onChange={(e) => setYear(Number(e.target.value))} />
          </Field>
          <Btn tone="primary" onClick={() => void addIntake()}>Add intake</Btn>
        </div>
      </Card>
    </Page>
  );
}
