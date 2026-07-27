import type { WidgetSubmissionResponse } from "./api";

// Shared between the chat flow and the document-upload flow -- both end
// with the exact same Stage 1 category summary, same honesty framing
// about Stage 2 not existing yet.
const CATEGORY_BLURBS: Record<string, (r: WidgetSubmissionResponse) => string> = {
  A: () => "Your profile is complete -- we'll search for the best-matching universities directly.",
  B: (r) => {
    switch (r.category_b?.resolution) {
      case "waived":
        return "Your English requirement is waived, based on your previous education.";
      case "moi_accepted":
        return "Your Medium of Instruction letter will be used to satisfy the English requirement.";
      default:
        return "We'll look for programs offering a conditional admission pathway while you arrange an English test.";
    }
  },
  C: (r) => {
    const c = r.category_c;
    const missingBudget = c?.missing_budget ?? false;
    const missingCountry = c?.missing_country ?? false;
    const budget = c?.provided_budget_annual_gbp;
    const budgetText = budget != null ? `£${budget.toLocaleString()}/year` : "your budget";
    const countriesText = (c?.provided_countries ?? []).join(", ");

    if (missingBudget && missingCountry) {
      return (
        "We don't have a fixed budget or country preference from you, so we'll check " +
        "across all tuition brackets (high, moderate, and low/no-tuition) and destinations."
      );
    }
    if (missingBudget) {
      return (
        `We've noted your interest in ${countriesText} -- we'll check across all ` +
        "tuition brackets (high, moderate, and low/no-tuition) there, since we don't " +
        "have a fixed budget from you."
      );
    }
    if (missingCountry) {
      return (
        `We've noted your budget of ${budgetText} -- we'll check across all ` +
        "destinations within that range, since we don't have a country preference from you."
      );
    }
    // unreachable in practice: category_c.applies implies at least one is missing
    return "We'll check across all tuition brackets and destinations.";
  },
  D: (r) =>
    `We noted a previous visa rejection for: ${r.category_d?.negative_filter_countries.join(", ")} -- we'll exclude those destinations from your matches.`,
};

// Renders the terminal state of EITHER flow -- the chat flow's own
// submit and the document-upload flow's review-screen submit both end up
// here, so a student sees identical copy regardless of which path they
// took.
export function ClassificationResult({ result }: { result: WidgetSubmissionResponse }) {
  if (result.status === "incomplete") {
    return (
      <>
        <p class="tw:font-semibold tw:text-white">We need a bit more before we can match you:</p>
        <ul class="tw:mt-2 tw:list-disc tw:space-y-1 tw:pl-4.5 tw:text-widget-ink/80">
          {result.problems.map((p, i) => (
            <li key={i}>{p}</li>
          ))}
        </ul>
      </>
    );
  }
  return (
    <>
      <p class="tw:font-semibold tw:text-white">
        Thanks! We&apos;ve classified your profile. Full university matching is coming in a future
        update — for now, here&apos;s your category summary:
      </p>
      <ul class="tw:mt-2 tw:list-disc tw:space-y-1 tw:pl-4.5 tw:text-widget-ink/80">
        {result.assigned_categories.map((c) => (
          <li key={c}>{CATEGORY_BLURBS[c](result)}</li>
        ))}
      </ul>
    </>
  );
}
