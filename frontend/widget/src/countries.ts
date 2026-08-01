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

export type SingleCountryValidationResult =
  | { ok: true; name: string }
  | { ok: false; invalidToken: string };

// Single-value counterpart to validateCountryList, for fields like
// nationality/current_residence_country that hold exactly one country, not
// a comma-separated list. Reuses the exact same i18n-iso-countries lookup --
// a comma-containing input (multiple countries) is rejected here too, since
// that doesn't make sense for a single-value field. Callers should only
// invoke this with non-blank trimmed text -- blank/optional handling is each
// call site's own concern, same as validateCountryList.
export function validateSingleCountry(rawInput: string): SingleCountryValidationResult {
  const result = validateCountryList(rawInput);
  if (!result.ok) return { ok: false, invalidToken: result.invalidTokens[0] };
  if (result.names.length !== 1) return { ok: false, invalidToken: rawInput.trim() };
  return { ok: true, name: result.names[0] };
}

// Reverse of validateSingleCountry's own lookup: a real ISO country NAME
// (already validated/normalized by validateSingleCountry, e.g.
// current_residence_country) -> its alpha-2 code, for auto-selecting the
// matching entry in PhoneCountrySelect's dial-code table (which is keyed by
// iso2, not name). Returns null for anything that doesn't resolve -- the
// caller falls back to no auto-selection, same as "no residence data given".
export function isoFromCountryName(name: string | null | undefined): string | null {
  if (!name) return null;
  return countries.getAlpha2Code(name, "en") ?? null;
}
