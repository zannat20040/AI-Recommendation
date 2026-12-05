"use client";

import { useState } from "react";
import { toast } from "sonner";
import { ApiError, api, IntakeDataFormSchema, type Intake, type IntakeData } from "@/lib/api";
import { confirmAction } from "@/lib/confirmAction";
import { Btn, Card, Field, Pill, inputCls } from "./ui";

type TextField =
  | "academic_requirement"
  | "english_requirement"
  | "country_specific_requirement"
  | "additional_requirements"
  | "fees"
  | "university_accommodation"
  | "private_accommodation";
type DateField =
  | "application_deadline"
  | "scholarship_deadline"
  | "deposit_deadline"
  | "cas_deadline"
  | "induction_date"
  | "course_start_date"
  | "latest_arrival_date";

const PARAGRAPHS: { key: TextField; label: string; hint?: string }[] = [
  { key: "academic_requirement", label: "Academic requirement" },
  { key: "english_requirement", label: "English requirement", hint: "One paragraph: accepted tests, scores, exemptions." },
  { key: "country_specific_requirement", label: "Country-specific requirement" },
  { key: "additional_requirements", label: "Additional requirements" },
  { key: "fees", label: "Fees", hint: "One paragraph: tuition, per year or total, who it applies to, deposit." },
  { key: "university_accommodation", label: "University accommodation" },
  { key: "private_accommodation", label: "Private accommodation" },
];
const DATES: { key: DateField; label: string }[] = [
  { key: "application_deadline", label: "Application deadline" },
  { key: "scholarship_deadline", label: "Scholarship deadline" },
  { key: "deposit_deadline", label: "Deposit deadline" },
  { key: "cas_deadline", label: "CAS deadline" },
  { key: "induction_date", label: "Induction date" },
  { key: "course_start_date", label: "Course start date" },
  { key: "latest_arrival_date", label: "Latest arrival date" },
];

function sourceOf(intake: Intake, field: string): string | null {
  const entry = intake.field_provenance[field] as { source?: string; locked?: boolean } | undefined;
  if (!entry?.source) return null;
  return entry.source === "manual" ? "edited by hand" : entry.source.replaceAll("_", " ");
}

function when(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "never";
}

export function IntakeEditor({
  uid,
  courseId,
  intake,
  onChanged,
}: {
  uid: string;
  courseId: number;
  intake: Intake;
  onChanged: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<IntakeData>(intake.data);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const inactive = intake.status === "inactive";

  const set = <K extends keyof IntakeData>(key: K, value: IntakeData[K]) => setData((d) => ({ ...d, [key]: value }));
  const text = (v: string) => (v.trim() === "" ? null : v);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      toast.error(err instanceof ApiError || err instanceof Error ? err.message : "Request failed");
    } finally {
      setBusy(false);
    }
  }

  const save = () =>
    run(async () => {
      const parsed = IntakeDataFormSchema.safeParse(data);
      if (!parsed.success) {
        setErrors(parsed.error.issues.map((i) => i.message));
        return;
      }
      setErrors([]);
      await api.saveIntakeData(uid, courseId, intake.id, parsed.data);
      toast.success("Saved");
      onChanged();
    });

  const push = () =>
    run(async () => {
      const result = await api.pushIntake(uid, courseId, intake.id);
      toast.success(
        result.scrape === "busy"
          ? "Saved. Another scrape is running; push again when it finishes."
          : "Sent for processing. Review it, then cut over to make it live.",
      );
      onChanged();
    });

  const refresh = () =>
    run(async () => {
      await api.createRun(uid, { mode: "refresh", intake_ids: [intake.id] });
      toast.success("Refresh started. Watch progress on the courses page.");
    });

  const changeStatus = (status: "active" | "inactive") =>
    confirmAction({
      description:
        status === "inactive"
          ? `Deactivate ${intake.label}? Its data stops being served after the next cutover. Nothing is deleted.`
          : `Reactivate ${intake.label}? You must refresh or edit it first, and then push and cut over.`,
      confirmLabel: status === "inactive" ? "Deactivate" : "Reactivate",
      destructive: status === "inactive",
      onConfirm: () =>
        void run(async () => {
          await api.setIntakeStatus(uid, courseId, intake.id, status, null);
          onChanged();
        }),
    });

  return (
    <Card
      title={intake.label}
      right={
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={inactive ? "red" : "green"}>{intake.status}</Pill>
          <Pill>{`${intake.fill_percent}% filled`}</Pill>
          {intake.needs_push && !inactive && <Pill tone="amber">changes not sent</Pill>}
          <Btn onClick={() => setOpen((v) => !v)}>{open ? "Hide" : "Open"}</Btn>
        </div>
      }
    >
      <p className="text-xs text-ink-muted">
        Last refreshed: {when(intake.last_refreshed_at)}
        {intake.last_refresh_state && intake.last_refresh_state !== "ok" ? ` (${intake.last_refresh_state})` : ""}
        {" · "}Last sent: {when(intake.pushed_at)}
      </p>
      {inactive && intake.inactive_reason && <p className="mt-1 text-xs text-status-red">{intake.inactive_reason}</p>}

      {open && (
        <div className="mt-4 space-y-4">
          {PARAGRAPHS.map(({ key, label, hint }) => (
            <Field key={key} label={label} hint={hint}>
              <textarea rows={3} className={inputCls} value={data[key] ?? ""} onChange={(e) => set(key, text(e.target.value))} />
              {sourceOf(intake, key) && <span className="text-[11px] text-ink-subtle">Source: {sourceOf(intake, key)}</span>}
            </Field>
          ))}
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Tuition per year (GBP)">
              <input type="number" min={0} className={inputCls} value={data.tuition_annual_gbp ?? ""} onChange={(e) => set("tuition_annual_gbp", e.target.value === "" ? null : Number(e.target.value))} />
            </Field>
            <Field label="Deposit (GBP)">
              <input type="number" min={0} className={inputCls} value={data.deposit_amount_gbp ?? ""} onChange={(e) => set("deposit_amount_gbp", e.target.value === "" ? null : Number(e.target.value))} />
            </Field>
            {DATES.map(({ key, label }) => (
              <Field key={key} label={label}>
                <input type="date" className={inputCls} value={data[key] ?? ""} onChange={(e) => set(key, e.target.value || null)} />
              </Field>
            ))}
          </div>
          <Field label="Required documents" hint="One per line.">
            <textarea rows={3} className={inputCls} value={data.required_documents.join("\n")} onChange={(e) => set("required_documents", e.target.value.split("\n").map((l) => l.trim()).filter(Boolean))} />
          </Field>
          <div>
            <p className="mb-1 text-xs font-semibold text-ink-nav">Scholarships</p>
            {data.scholarships.map((s, i) => (
              <div key={i} className="mb-2 grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                <input className={inputCls} placeholder="Name" value={s.name} onChange={(e) => set("scholarships", data.scholarships.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} />
                <input className={inputCls} placeholder="Amount" value={s.amount ?? ""} onChange={(e) => set("scholarships", data.scholarships.map((x, j) => (j === i ? { ...x, amount: text(e.target.value) } : x)))} />
                <Btn tone="danger" onClick={() => set("scholarships", data.scholarships.filter((_, j) => j !== i))}>Remove</Btn>
              </div>
            ))}
            <div className="flex flex-wrap items-center gap-3">
              <Btn onClick={() => set("scholarships", [...data.scholarships, { name: "", amount: null, eligibility: null, deadline: null }])}>Add scholarship</Btn>
              <label className="flex items-center gap-2 text-xs text-ink">
                <input type="checkbox" checked={data.no_scholarship} onChange={(e) => set("no_scholarship", e.target.checked)} />
                Reviewed: this intake has no scholarship
              </label>
            </div>
          </div>
          {errors.map((e) => <p key={e} className="text-xs text-status-red">{e}</p>)}
          <div className="flex flex-wrap gap-2 border-t border-line pt-3">
            <Btn tone="primary" disabled={busy} onClick={() => void save()}>Save</Btn>
            <Btn disabled={busy || inactive} onClick={() => void push()}>
              Send to students&apos; data (staging)
            </Btn>
            <Btn disabled={busy || inactive} onClick={() => void refresh()}>Refresh from website</Btn>
            {inactive ? (
              <Btn disabled={busy} onClick={() => changeStatus("active")}>Reactivate</Btn>
            ) : (
              <Btn tone="danger" disabled={busy} onClick={() => changeStatus("inactive")}>Deactivate</Btn>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
