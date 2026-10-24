import type { ComponentChildren } from "preact";
import { CGPA_SCALES, type CgpaScale, type FieldSourceInfo } from "./api";
import { CGPA_STEP, ENGLISH_TEST_SCORE_RANGES, IELTS_SCORE_STEP } from "./steps";
import { TagChipInput } from "./TagChipInput";
import type { ReviewForm } from "./reviewForm";

// Mirrors the review-modal source-tag pattern from the admin panel
// (frontend/admin/src/app/alumni/page.tsx's FieldSourceTag) but simplified
// for a student: just the filename(s), a warning style when sources
// disagreed. No per-source upload_id, no click-through -- a student has no
// use for that level of detail. Note: the field_sources API only tells us
// WHICH documents disagreed, never each one's individual value, so (same
// as the admin panel) there's no real per-source value to offer a picker
// over -- this is a passive indicator, not an interactive control.
export function SourceTag({ source }: { source?: FieldSourceInfo }) {
  if (!source || source.filenames.length === 0) return null;
  const filenames = source.filenames.join(", ");
  // Conflict = amber ("needs a look"), not red -- red stays reserved for
  // genuine errors/destructive actions (matches the admin panel's status-
  // color split and its --color-health-amber token, same #ffb43c value).
  const cls = source.conflicting
    ? "tw:border-[#EADFC4] tw:bg-[rgba(217,145,32,0.12)] tw:text-[#B4791A]"
    : "tw:border-widget-border tw:bg-[#F1F3F8] tw:text-widget-ink-faint";
  return (
    <span
      title={source.conflicting ? `Sources disagree: ${filenames}` : filenames}
      // max-w-[min(220px,100%)] (2026-10 real fix): a plain fixed 220px cap
      // could exceed a narrow review card's actual available width, so the
      // pill itself overflowed the card before `truncate`'s own ellipsis
      // ever got a chance to kick in -- capping it at the container's own
      // width too means it always truncates to whatever room really exists.
      class={`tw:max-w-[min(220px,100%)] tw:min-w-0 tw:truncate tw:rounded-full tw:border tw:px-[9px] tw:h-5 tw:text-[10px] tw:font-semibold tw:leading-5 tw:font-mono tw:inline-flex tw:items-center ${cls}`}
    >
      {filenames}
    </span>
  );
}

function FieldLabel({ children, source }: { children: ComponentChildren; source?: FieldSourceInfo }) {
  return (
    <div class="tw:mb-2 tw:flex tw:flex-wrap tw:items-center tw:gap-2">
      <span class="tw:text-[12.5px] tw:font-semibold tw:text-[#0C1730]">{children}</span>
      <SourceTag source={source} />
    </div>
  );
}

const FIELD_INPUT_CLASSES =
  "tw:w-full tw:box-border tw:rounded-lg tw:border tw:border-widget-border tw:bg-[#FBFCFE] tw:px-[13px] tw:h-10 tw:text-[13.5px] tw:text-widget-ink tw:outline-none tw:focus-visible:border-widget-primary tw:focus-visible:bg-widget-surface";

function borderClass(hasError: boolean): string {
  return hasError ? "tw:border-widget-error/50" : "tw:border-widget-border";
}

export function UploadReviewStep({
  form,
  formErrors,
  fieldSources,
  documentErrors,
  fieldRefs,
  set,
  addCountryTag,
  removeCountryTag,
  onSubmit,
}: {
  form: ReviewForm;
  formErrors: Record<string, string>;
  fieldSources: Record<string, FieldSourceInfo>;
  documentErrors: Record<string, string>;
  fieldRefs: { current: Record<string, HTMLElement | null> };
  set: <K extends keyof ReviewForm>(key: K, value: ReviewForm[K]) => void;
  addCountryTag: (field: "visa_rejection_history" | "preferred_countries", rawToken: string) => void;
  removeCountryTag: (field: "visa_rejection_history" | "preferred_countries", index: number) => void;
  onSubmit: (event: Event) => void;
}) {
  const refs = fieldRefs.current;
  return (
    <form onSubmit={onSubmit} class="tw:flex tw:flex-col tw:gap-[18px]">
      <div class="tw:flex tw:items-start tw:gap-[11px] tw:rounded-[10px] tw:bg-[#ECF8F3] tw:border tw:border-[#C9E9DC] tw:p-[12px_14px]">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#0F7A5A" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" class="tw:shrink-0 tw:mt-px"><path d="M20 6 9 17l-5-5"></path></svg>
        <span class="tw:text-[13px] tw:leading-[1.55] tw:text-[#12604A]">We pulled details out of your documents. Check them over and fill in whatever's missing.</span>
      </div>

      {Object.keys(documentErrors).length > 0 && (
        <div class="tw:rounded-xl tw:border tw:border-widget-error/30 tw:bg-widget-error-bg tw:px-4 tw:py-3 tw:text-xs tw:font-semibold tw:leading-relaxed tw:text-widget-error-tint">
          Some documents couldn&apos;t be processed:{" "}
          {Object.entries(documentErrors)
            .map(([filename, msg]) => `${filename} (${msg})`)
            .join("; ")}
        </div>
      )}

      <label ref={(el) => { refs.previous_major = el; }}>
        <FieldLabel source={fieldSources.previous_major}>Previous major / field of study</FieldLabel>
        <input
          maxLength={255}
          value={form.previous_major}
          onInput={(e) => set("previous_major", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.previous_major)}`}
        />
        {formErrors.previous_major && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.previous_major}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.previous_degree_level = el; }}>
        <FieldLabel source={fieldSources.previous_degree_level}>Previous degree level</FieldLabel>
        <input
          maxLength={100}
          value={form.previous_degree_level}
          onInput={(e) => set("previous_degree_level", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.previous_degree_level)}`}
        />
        {formErrors.previous_degree_level && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.previous_degree_level}
          </p>
        )}
      </label>

      <label>
        <FieldLabel>CGPA/GPA scale</FieldLabel>
        <select
          value={form.cgpa_scale}
          onChange={(e) => set("cgpa_scale", Number((e.target as HTMLSelectElement).value) as CgpaScale)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
        >
          {CGPA_SCALES.map((scale) => (
            <option key={scale} value={scale}>
              Out of {scale}
            </option>
          ))}
        </select>
      </label>

      <label ref={(el) => { refs.cgpa = el; }}>
        <FieldLabel source={fieldSources.cgpa}>
          CGPA/GPA (optional if you have a grade descriptor instead)
        </FieldLabel>
        <input
          type="number"
          step={CGPA_STEP}
          value={form.cgpa}
          onInput={(e) => set("cgpa", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.cgpa)}`}
        />
        {formErrors.cgpa && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">{formErrors.cgpa}</p>
        )}
      </label>

      <label ref={(el) => { refs.grade_descriptor = el; }}>
        <FieldLabel source={fieldSources.grade_descriptor}>
          Grade descriptor (optional if you have a CGPA/GPA instead)
        </FieldLabel>
        <input
          maxLength={255}
          value={form.grade_descriptor}
          onInput={(e) => set("grade_descriptor", (e.target as HTMLInputElement).value)}
          placeholder="e.g. First Class Honours, Distinction"
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.grade_descriptor)}`}
        />
        {formErrors.grade_descriptor && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.grade_descriptor}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.desired_degree_level = el; }}>
        <FieldLabel>Degree level you&apos;re applying for next</FieldLabel>
        <input
          maxLength={100}
          value={form.desired_degree_level}
          onInput={(e) => set("desired_degree_level", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.desired_degree_level)}`}
        />
        {formErrors.desired_degree_level && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.desired_degree_level}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.desired_course = el; }}>
        <FieldLabel>Specific course or program (optional)</FieldLabel>
        <input
          maxLength={255}
          value={form.desired_course}
          onInput={(e) => set("desired_course", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.desired_course)}`}
        />
        {formErrors.desired_course && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.desired_course}
          </p>
        )}
      </label>

      <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
        <input
          type="checkbox"
          checked={form.has_english_test}
          onChange={(e) => set("has_english_test", (e.target as HTMLInputElement).checked)}
          class="tw:h-4 tw:w-4 tw:accent-widget-primary"
        />
        I have an English test score <SourceTag source={fieldSources.english_test} />
      </label>

      {form.has_english_test && (
        <>
          <label>
            <FieldLabel>Test type</FieldLabel>
            <select
              value={form.english_test_type}
              onChange={(e) =>
                set("english_test_type", (e.target as HTMLSelectElement).value as ReviewForm["english_test_type"])
              }
              class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
            >
              <option value="ielts">IELTS</option>
              <option value="pte">PTE</option>
              <option value="toefl">TOEFL</option>
              <option value="other">Other</option>
            </select>
          </label>
          <label ref={(el) => { refs.english_test_score = el; }}>
            <FieldLabel>Score</FieldLabel>
            <input
              type="number"
              step={form.english_test_type === "ielts" ? IELTS_SCORE_STEP : "any"}
              min={(ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ?? ENGLISH_TEST_SCORE_RANGES.ielts).min}
              max={(ENGLISH_TEST_SCORE_RANGES[form.english_test_type] ?? ENGLISH_TEST_SCORE_RANGES.ielts).max}
              value={form.english_test_score}
              onInput={(e) => set("english_test_score", (e.target as HTMLInputElement).value)}
              class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.english_test_score)}`}
            />
            {formErrors.english_test_score && (
              <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
                {formErrors.english_test_score}
              </p>
            )}
          </label>
        </>
      )}
      {!form.has_english_test && (
        <>
          <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
            <input
              type="checkbox"
              checked={form.previous_education_fully_english}
              onChange={(e) => set("previous_education_fully_english", (e.target as HTMLInputElement).checked)}
              class="tw:h-4 tw:w-4 tw:accent-widget-primary"
            />
            Was your previous degree taught entirely in English?{" "}
            <SourceTag source={fieldSources.previous_education_fully_english} />
          </label>
          <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
            <input
              type="checkbox"
              checked={form.moi_accepted}
              onChange={(e) => set("moi_accepted", (e.target as HTMLInputElement).checked)}
              class="tw:h-4 tw:w-4 tw:accent-widget-primary"
            />
            Do you have an accepted Medium of Instruction (MOI) letter?{" "}
            <SourceTag source={fieldSources.moi_accepted} />
          </label>
        </>
      )}

      <label ref={(el) => { refs.work_experience_years = el; }}>
        <FieldLabel source={fieldSources.work_experience_years}>Years of work experience (optional)</FieldLabel>
        <input
          type="number"
          min={0}
          value={form.work_experience_years}
          onInput={(e) => set("work_experience_years", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.work_experience_years)}`}
        />
        {formErrors.work_experience_years && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.work_experience_years}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.publications_count = el; }}>
        <FieldLabel source={fieldSources.publications_count}>Publications (optional)</FieldLabel>
        <input
          type="number"
          min={0}
          value={form.publications_count}
          onInput={(e) => set("publications_count", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.publications_count)}`}
        />
        {formErrors.publications_count && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.publications_count}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.nationality = el; }}>
        {/* "Country of nationality" not "Nationality" -- validation
            checks real ISO country names, which don't recognize a
            demonym adjective ("Bangladeshi"); see steps.ts's
            nationality step comment for the verified detail. */}
        <FieldLabel source={fieldSources.nationality}>Country of nationality (optional)</FieldLabel>
        <input
          maxLength={100}
          value={form.nationality}
          onInput={(e) => set("nationality", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.nationality)}`}
        />
        {formErrors.nationality && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.nationality}
          </p>
        )}
      </label>

      <label ref={(el) => { refs.current_residence_country = el; }}>
        <FieldLabel source={fieldSources.current_residence_country}>
          Country you currently live in (optional)
        </FieldLabel>
        <input
          maxLength={100}
          value={form.current_residence_country}
          onInput={(e) => set("current_residence_country", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.current_residence_country)}`}
        />
        {formErrors.current_residence_country && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.current_residence_country}
          </p>
        )}
      </label>

      <div ref={(el) => { refs.visa_rejection_history = el; }}>
        <FieldLabel source={fieldSources.visa_rejection_history}>
          Visa rejection history, if any (optional)
        </FieldLabel>
        <TagChipInput
          chips={form.visa_rejection_history}
          onAdd={(token) => addCountryTag("visa_rejection_history", token)}
          onRemove={(i) => removeCountryTag("visa_rejection_history", i)}
          placeholder="Type a country and press Enter..."
          ariaLabel="Visa rejection history"
        />
        {formErrors.visa_rejection_history && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.visa_rejection_history}
          </p>
        )}
      </div>

      <div class="tw:mt-0.5 tw:-mb-0.5 tw:border-t tw:border-white/[0.07]" />
      <p class="tw:text-[11.5px] tw:font-medium tw:leading-[1.6] tw:text-widget-ink/35">
        These last four can&apos;t come from your documents — fill them in if you have a
        preference, or leave them blank.
      </p>

      <label ref={(el) => { refs.budget_annual_gbp = el; }}>
        <FieldLabel>Annual budget in GBP (optional)</FieldLabel>
        <input
          type="number"
          min={0}
          value={form.budget_annual_gbp}
          onInput={(e) => set("budget_annual_gbp", (e.target as HTMLInputElement).value)}
          class={`${FIELD_INPUT_CLASSES} ${borderClass(!!formErrors.budget_annual_gbp)}`}
        />
        {formErrors.budget_annual_gbp && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.budget_annual_gbp}
          </p>
        )}
      </label>

      <div ref={(el) => { refs.preferred_countries = el; }}>
        <FieldLabel>Preferred countries (optional)</FieldLabel>
        <TagChipInput
          chips={form.preferred_countries}
          onAdd={(token) => addCountryTag("preferred_countries", token)}
          onRemove={(i) => removeCountryTag("preferred_countries", i)}
          placeholder="Type a country and press Enter..."
          ariaLabel="Preferred countries"
        />
        {formErrors.preferred_countries && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.preferred_countries}
          </p>
        )}
      </div>

      <label>
        <FieldLabel>Preferred intake (optional)</FieldLabel>
        <input
          maxLength={50}
          value={form.intake_preference}
          onInput={(e) => set("intake_preference", (e.target as HTMLInputElement).value)}
          placeholder="e.g. September 2026"
          class={`${FIELD_INPUT_CLASSES} ${borderClass(false)}`}
        />
      </label>

      <label class="tw:flex tw:items-center tw:gap-2.5 tw:text-[13px] tw:font-semibold tw:text-widget-ink/70">
        <input
          type="checkbox"
          checked={form.scholarship_required}
          onChange={(e) => set("scholarship_required", (e.target as HTMLInputElement).checked)}
          class="tw:h-4 tw:w-4 tw:accent-widget-primary"
        />
        Would you need a scholarship to help fund your studies?
      </label>

      <div ref={(el) => { refs.priority = el; }}>
        <FieldLabel>Would you like a counsellor to reach out to you directly?</FieldLabel>
        <div class="tw:flex tw:gap-2.5">
          <button
            type="button"
            onClick={() => set("priority", "high")}
            class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
              form.priority === "high"
                ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-widget-ink"
                : "tw:border-widget-border tw:bg-[#FBFCFE] tw:text-widget-ink/60"
            }`}
          >
            Yes
          </button>
          <button
            type="button"
            onClick={() => set("priority", "low")}
            class={`tw:flex-1 tw:rounded-[10px] tw:border tw:px-4 tw:py-2.5 tw:text-[13px] tw:font-bold tw:outline-none ${
              form.priority === "low"
                ? "tw:border-widget-primary tw:bg-widget-primary/18 tw:text-widget-ink"
                : "tw:border-widget-border tw:bg-[#FBFCFE] tw:text-widget-ink/60"
            }`}
          >
            No
          </button>
        </div>
        {formErrors.priority && (
          <p class="tw:mt-1.5 tw:text-[11.5px] tw:font-semibold tw:text-widget-error-tint">
            {formErrors.priority}
          </p>
        )}
      </div>

      <div class="tw:pt-0.5 tw:border-t tw:border-widget-border-subtle"></div>
      <span class="tw:text-xs tw:leading-[1.6] tw:text-[#8A93A3]">The last few can't come from documents — add them if you have a preference, or leave them blank.</span>
      <button
        type="submit"
        class="tw:h-[42px] tw:w-full tw:rounded-lg tw:border-0 tw:bg-widget-navy-deep tw:text-[13.5px] tw:font-semibold tw:text-white tw:cursor-pointer tw:hover:bg-widget-primary"
      >
        Submit and see my matches
      </button>
    </form>
  );
}
