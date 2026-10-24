import type { WidgetSubmissionResponse } from "./api";

const CATEGORY_BLURBS: Record<string, (r: WidgetSubmissionResponse) => string> = {
  A: () => "Your profile is complete -- we'll search for the best-matching universities directly.",
  B: (r) => {
    switch (r.category_b?.resolution) {
      case "waived": return "Your English requirement is waived, based on your previous education.";
      case "moi_accepted": return "Your Medium of Instruction letter will be used to satisfy the English requirement.";
      default: return "We'll look for programs offering a conditional admission pathway while you arrange an English test.";
    }
  },
  C: (r) => {
    const c = r.category_c;
    const missingBudget = c?.missing_budget ?? false;
    const missingCountry = c?.missing_country ?? false;
    const budget = c?.provided_budget_annual_gbp;
    const budgetText = budget != null ? `£${budget.toLocaleString()}/year` : "your budget";
    const countriesText = (c?.provided_countries ?? []).join(", ");
    if (missingBudget && missingCountry) return "We don't have a fixed budget or country preference from you, so we'll check across all tuition brackets and destinations.";
    if (missingBudget) return `We've noted your interest in ${countriesText} -- we'll check across all tuition brackets there.`;
    if (missingCountry) return `We've noted your budget of ${budgetText} -- we'll check across all destinations within that range.`;
    return "We'll check across all tuition brackets and destinations.";
  },
  D: (r) => `We noted a previous visa rejection for: ${r.category_d?.negative_filter_countries.join(", ")} -- we'll exclude those destinations from your matches.`,
};

export function ClassificationResult({ result }: { result: WidgetSubmissionResponse }) {
  if (result.status === "incomplete") {
    return (
      <>
        <p class="tw:font-semibold tw:text-widget-ink">We need a bit more before we can match you:</p>
        <ul class="tw:m-0 tw:mt-2 tw:list-disc tw:pl-4.5 tw:space-y-1 tw:text-widget-ink-muted">
          {result.problems.map((p, i) => (<li key={i}>{p}</li>))}
        </ul>
      </>
    );
  }
  return (
    <>
      <p class="tw:font-semibold tw:text-widget-ink">Thanks! We've classified your profile. Here's your category summary:</p>
      <ul class="tw:m-0 tw:mt-2 tw:list-disc tw:pl-4.5 tw:space-y-1 tw:text-widget-ink-muted">
        {result.assigned_categories.map((c) => (<li key={c}>{CATEGORY_BLURBS[c](result)}</li>))}
      </ul>
    </>
  );
}
