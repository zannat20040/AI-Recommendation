import { useEffect, useState } from "react";
import { api, type UniversityMetadata } from "@/lib/api";
import type { RunFn } from "./types";

const NUMERIC_REQUIREMENT_FIELDS = [
  { key: "min_ielts_required", label: "Min IELTS", step: 0.5, min: 0, max: 9 },
  { key: "min_pte_required", label: "Min PTE", step: 1, min: 10, max: 90 },
  {
    key: "min_ielts_equivalent_required",
    label: "Min IELTS-equivalent (internal test)",
    step: 1,
    min: 0,
    max: 9,
  },
  { key: "min_cgpa_required", label: "Min CGPA", step: 0.01, min: 0.01, max: 100 },
  { key: "max_study_gap_years", label: "Max study gap (years)", step: 1, min: 0, max: 20 },
  {
    key: "average_tuition_fee_annual_gbp",
    label: "Avg tuition fee (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
  {
    key: "average_living_cost_annual_gbp",
    label: "Avg living cost (GBP/yr)",
    step: 1,
    min: 0,
    max: undefined,
  },
] as const;

const TRI_STATE_REQUIREMENT_FIELDS = [
  { key: "moi_allowed", label: "MOI letter accepted" },
  { key: "ielts_equivalent_allowed", label: "IELTS-equivalent tests accepted" },
  { key: "scholarship_available", label: "Scholarship available" },
] as const;

const ARRAY_REQUIREMENT_FIELDS = [
  { key: "available_intakes", label: "Available intakes" },
  { key: "available_degrees", label: "Available degrees" },
] as const;

const TEXT_REQUIREMENT_FIELDS = [
  { key: "apply_url", label: "Apply URL" },
  {
    key: "official_website_url",
    label: "Official website (used by the pipeline agent's web research)",
  },
] as const;

const ALL_REQUIREMENT_FIELD_KEYS = [
  ...NUMERIC_REQUIREMENT_FIELDS.map((f) => f.key),
  ...TRI_STATE_REQUIREMENT_FIELDS.map((f) => f.key),
  ...ARRAY_REQUIREMENT_FIELDS.map((f) => f.key),
  ...TEXT_REQUIREMENT_FIELDS.map((f) => f.key),
];

function requirementCompleteness(metadata: UniversityMetadata): {
  confirmedCount: number;
  totalCount: number;
  percent: number;
} {
  const totalCount = ALL_REQUIREMENT_FIELD_KEYS.length;
  const confirmedCount = ALL_REQUIREMENT_FIELD_KEYS.filter((key) => metadata[key] !== null).length;
  return { confirmedCount, totalCount, percent: Math.round((100 * confirmedCount) / totalCount) };
}

function triStateToInput(value: boolean | null): string {
  if (value === true) return "true";
  if (value === false) return "false";
  return "";
}

export function RequirementsCard({
  id,
  metadata,
  busy,
  run,
}: {
  id: string;
  metadata: UniversityMetadata;
  busy: boolean;
  run: RunFn;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const [metadataKey, setMetadataKey] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (metadata.last_updated !== metadataKey) {
      setMetadataKey(metadata.last_updated);
      setValues({
        min_ielts_required: metadata.min_ielts_required?.toString() ?? "",
        min_pte_required: metadata.min_pte_required?.toString() ?? "",
        min_ielts_equivalent_required: metadata.min_ielts_equivalent_required?.toString() ?? "",
        min_cgpa_required: metadata.min_cgpa_required?.toString() ?? "",
        max_study_gap_years: metadata.max_study_gap_years?.toString() ?? "",
        moi_allowed: triStateToInput(metadata.moi_allowed),
        ielts_equivalent_allowed: triStateToInput(metadata.ielts_equivalent_allowed),
        scholarship_available: triStateToInput(metadata.scholarship_available),
        average_tuition_fee_annual_gbp: metadata.average_tuition_fee_annual_gbp?.toString() ?? "",
        average_living_cost_annual_gbp: metadata.average_living_cost_annual_gbp?.toString() ?? "",
        available_intakes: metadata.available_intakes?.join(", ") ?? "",
        available_degrees: metadata.available_degrees?.join(", ") ?? "",
        apply_url: metadata.apply_url ?? "",
        official_website_url: metadata.official_website_url ?? "",
      });
      setTouched(new Set());
      setFormError(null);
    }
  }, [metadata, metadataKey]);

  function markTouched(key: string, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
    setTouched((prev) => new Set(prev).add(key));
  }

  function buildPatch(): Record<string, number | boolean | string[] | string | null> | null {
    const patch: Record<string, number | boolean | string[] | string | null> = {};
    for (const field of NUMERIC_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      if (raw === "") {
        patch[field.key] = null;
        continue;
      }
      const parsed = Number(raw);
      if (Number.isNaN(parsed)) {
        setFormError(`${field.label} must be a number, or blank to clear it.`);
        return null;
      }
      patch[field.key] = parsed;
    }
    for (const field of TRI_STATE_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key];
      patch[field.key] = raw === "" ? null : raw === "true";
    }
    for (const field of ARRAY_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      patch[field.key] =
        raw === ""
          ? null
          : raw
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
    }
    for (const field of TEXT_REQUIREMENT_FIELDS) {
      if (!touched.has(field.key)) continue;
      const raw = values[field.key].trim();
      patch[field.key] = raw === "" ? null : raw;
    }
    return patch;
  }

  const { confirmedCount, totalCount } = requirementCompleteness(metadata);
  const unverifiedCount = totalCount - confirmedCount;

  // Same verified/unverified color pair reused identically across all 4
  // field-type blocks below -- centralized once instead of recomputing the
  // same 3 classes 4 times. borderColor/bgColor have no matching design
  // token (arbitrary values); note/dot map onto existing status-green /
  // status-amber tokens exactly.
  function fieldClasses(verified: boolean) {
    return {
      input: verified ? "border-[#BFE3D3] bg-[#F6FCF9]" : "border-[#EADFC4] bg-[#FFFDF7]",
      note: verified ? "text-status-green" : "text-status-amber",
      dot: verified ? "bg-status-green-dot" : "bg-health-amber",
    };
  }

  return (
    <section className="bg-white border border-line rounded-xl overflow-hidden">
      {/* Card header */}
      <div className="py-4 px-5 border-b border-[#EEF0F5] flex flex-wrap items-center gap-3">
        <div className="min-w-55">
          <div className="font-display text-[15px] font-semibold tracking-[-0.02em] text-ink-strong">
            Admission requirements &amp; costs
          </div>
          <div className="mt-1 text-[12.5px] text-ink-faint text-pretty">
            What students need to qualify, and what it costs — shown to students once confirmed.
          </div>
        </div>
        <div
          className={`ml-auto inline-flex items-center gap-1.75 text-[12px] font-semibold whitespace-nowrap ${
            unverifiedCount === 0 ? "text-status-green" : "text-status-amber"
          }`}
        >
          <span className={`h-1.5 w-1.5 rounded-full ${unverifiedCount === 0 ? "bg-status-green-dot" : "bg-health-amber"}`} />
          {unverifiedCount === 0
            ? "All fields confirmed"
            : `${unverifiedCount} field${unverifiedCount === 1 ? "" : "s"} need your review`}
        </div>
      </div>

      {/* Fields */}
      <div className="p-5 grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-4">
        {NUMERIC_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <input
                type="number"
                step={field.step}
                min={field.min}
                max={field.max}
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified"
                className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              />
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TRI_STATE_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <select
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                className={`w-full h-9.5 px-2.5 rounded-[7px] border font-sans text-[13px] text-ink outline-none cursor-pointer focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              >
                <option value="">Not yet verified</option>
                <option value="true">Yes</option>
                <option value="false">No</option>
              </select>
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {ARRAY_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <input
                type="text"
                value={values[field.key] ?? ""}
                onChange={(e) => markTouched(field.key, e.target.value)}
                placeholder="Not yet verified (comma-separated)"
                className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
              />
              {!touched.has(field.key) && (
                <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${fc.note}`}>
                  <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                  {verified ? "Confirmed by you" : "Not yet verified"}
                </span>
              )}
            </div>
          );
        })}
        {TEXT_REQUIREMENT_FIELDS.map((field) => {
          const verified = metadata[field.key] !== null;
          const fc = fieldClasses(verified);
          return (
            <div key={field.key} className="flex flex-col gap-1.5 col-span-full">
              <label className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-ink-faint">
                {field.label}
              </label>
              <div className="max-w-[420px]">
                <input
                  type="text"
                  value={values[field.key] ?? ""}
                  onChange={(e) => markTouched(field.key, e.target.value)}
                  placeholder="https://university.edu/apply"
                  className={`w-full h-9.5 px-3 rounded-[7px] border font-sans text-[13px] text-ink outline-none focus:border-primary focus:shadow-focus-ring ${fc.input}`}
                />
                {!touched.has(field.key) && (
                  <span className={`inline-flex items-center gap-1.5 text-[11px] font-medium mt-1.5 ${fc.note}`}>
                    <span className={`h-1.25 w-1.25 rounded-full ${fc.dot}`} />
                    {verified ? "Confirmed by you" : "Not yet verified"}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {formError && (
        <p className="px-5 text-[13px] text-status-red-tint">{formError}</p>
      )}

      {/* Footer */}
      <div className="py-3.5 px-5 border-t border-[#EEF0F5] bg-surface-subtle flex flex-wrap items-center gap-3.5">
        <div className="flex-[1_1_300px] text-[11.5px] leading-[1.55] text-ink-faint text-pretty">
          Editing here overrides what we pulled automatically. It&apos;s recorded separately from
          scrape-confirmed values, but counts as confirmed either way.
        </div>
        <button
          type="button"
          disabled={busy || touched.size === 0}
          onClick={() => {
            setFormError(null);
            const patch = buildPatch();
            if (patch === null) return;
            void run("Save requirements", () => api.updateRequirements(id, patch));
          }}
          className={`h-9.5 px-4 rounded-[7px] border border-transparent bg-navy-deep text-white font-sans text-[12.5px] font-semibold cursor-pointer hover:bg-[#17356E] ${
            busy || touched.size === 0 ? "opacity-45" : "opacity-100"
          }`}
        >
          Save changes{touched.size > 0 ? ` (${touched.size})` : ""}
        </button>
      </div>
    </section>
  );
}
