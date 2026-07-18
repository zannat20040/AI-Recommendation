import countries from "i18n-iso-countries";
import en from "i18n-iso-countries/langs/en.json" with { type: "json" };

countries.registerLocale(en);

export type CountryValidationResult =
  | { ok: true; names: string[] }
  | { ok: false; invalidTokens: string[] };

// Validates a comma-separated free-text answer against real ISO 3166-1
// country names/aliases (i18n-iso-countries) instead of guessing at
// negative-response phrasing. Anything that doesn't resolve to a real
// country -- typos, garbage, "i dnt hve any rejection"-style non-answers --
// fails validation entirely (never partially accepted) so the caller can
// prompt inline for a correction or Skip, rather than silently storing it.
export function validateCountryList(rawInput: string): CountryValidationResult {
  const tokens = rawInput
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  if (tokens.length === 0) return { ok: true, names: [] };

  const names: string[] = [];
  const invalidTokens: string[] = [];
  for (const token of tokens) {
    const code = countries.getAlpha2Code(token, "en");
    if (code) {
      // getName() can't actually fail for a code getAlpha2Code just
      // returned, but its type signature allows undefined -- fall back to
      // the user's original token rather than an unsafe assertion.
      names.push(countries.getName(code, "en") ?? token);
    } else {
      invalidTokens.push(token);
    }
  }
  return invalidTokens.length > 0 ? { ok: false, invalidTokens } : { ok: true, names };
}
