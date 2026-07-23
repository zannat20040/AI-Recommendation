import countries from "i18n-iso-countries";
import en from "i18n-iso-countries/langs/en.json" with { type: "json" };

countries.registerLocale(en);

export type CountryValidationResult =
  | { ok: true; name: string }
  | { ok: false };

export function validateCountry(rawInput: string): CountryValidationResult {
  const token = rawInput.trim();
  if (token === "") return { ok: true, name: "" };

  const code = countries.getAlpha2Code(token, "en");
  if (!code) return { ok: false };

  return { ok: true, name: countries.getName(code, "en") ?? token };
}
