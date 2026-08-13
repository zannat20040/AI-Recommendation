"""Free-text country name normalization, shared by the university-create
path (app/services/universities.py) and the Excel-import pipeline
(app/services/excel_import.py, via universities.create_university).
"""

import re

import pycountry


class InvalidCountryError(Exception):
    def __init__(self, value: str) -> None:
        super().__init__(f"{value!r} is not a recognized country name")
        self.value = value


# "UK" is common enough to support explicitly: it isn't a real ISO code (that's "GB"),
# so pycountry.lookup() doesn't recognize it, and it's too short (2 chars) to safely
# route through the fuzzy tier below without reopening the false-positive problem that
# tier exists to avoid (see the "ab"/"zz"/"q" cases in validate_country_name's tests).
#
# The other 5 entries are real, verified gaps (Sprint 9 Excel-import, 2026-07-30):
# pycountry's lookup() AND search_fuzzy() BOTH fail on these common English names,
# not just one tier -- real-checked against the installed pycountry 26.2.16, not
# assumed. Each maps to that exact package's current canonical name:
# - "turkey" -> official UN rename, 2022 (pycountry's own name is now "Türkiye" --
#   neither lookup() nor fuzzy search bridges the old common name to it at all).
# - "swaziland" -> official rename, 2018 ("Eswatini").
# - "cape verde" -> official rename, 2013 ("Cabo Verde").
# - "ivory coast" / "burma" -> long-standing common English names for
#   "Côte d'Ivoire" / "Myanmar" that pycountry's fuzzy tier doesn't reach either.
# Real-checked systematically against ~20 other common/informal names (Holland,
# Russia, Burma's neighbors, renamed states like Macedonia/Czech Republic) --
# those already resolve correctly via lookup()/fuzzy without needing an alias;
# this is not a blind patch of only the 2 originally-reported failures.
_KNOWN_ALIASES = {
    "uk": "United Kingdom",
    # Derived from pycountry itself (by ISO alpha-2), not hardcoded as a
    # literal accented string -- self-updating if pycountry's own data
    # changes again, and avoids a source file carrying a literal non-ASCII
    # value that a future copy/paste or encoding mishap could corrupt.
    "turkey": pycountry.countries.get(alpha_2="TR").name,
    "swaziland": "Eswatini",
    "cape verde": "Cabo Verde",
    "ivory coast": pycountry.countries.get(alpha_2="CI").name,
    "burma": "Myanmar",
}

# "St. X"/"St X" is a common real-world abbreviation for "Saint X" -- real-
# checked against all 7 actual Saint-prefixed pycountry names (Saint Kitts and
# Nevis, Saint Lucia, Saint Vincent and the Grenadines, Saint Helena Ascension
# and Tristan da Cunha, Saint Pierre and Miquelon, Saint Martin (French part),
# Saint Barthélemy): EVERY one fails both lookup() and search_fuzzy() when
# abbreviated, not just Saint Kitts. A general prefix expansion covers all 7
# (and any future one) instead of hardcoding 7 aliases. Requires a space (or
# period+space) after "st" so it never touches an unrelated word that merely
# starts with those two letters.
_ST_ABBREVIATION = re.compile(r"^st\.?\s+", re.IGNORECASE)


def validate_country_name(value: str) -> str:
    """Resolve a free-text country name to its canonical form, or raise InvalidCountryError.

    Precise match first (handles official/common names, alpha-2/3, numeric codes),
    then a fuzzy fallback for informal aliases ("Russia", "Holland") that lookup() misses.
    Fuzzy matching alone false-positives on very short garbage strings, so anything
    under 3 characters is rejected outright before the fuzzy tier runs.
    """
    trimmed = value.strip()
    alias = _KNOWN_ALIASES.get(trimmed.lower())
    if alias:
        return alias
    if len(trimmed) < 3:
        raise InvalidCountryError(value)
    expanded = _ST_ABBREVIATION.sub("Saint ", trimmed)
    try:
        return pycountry.countries.lookup(expanded).name
    except LookupError:
        pass
    try:
        return pycountry.countries.search_fuzzy(expanded)[0].name
    except LookupError:
        raise InvalidCountryError(value) from None
