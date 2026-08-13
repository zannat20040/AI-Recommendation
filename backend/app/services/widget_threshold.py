"""Stage 1's minimum-threshold check: sanity-checks the core academic
fields in ways Pydantic's type system alone can't. Runs BEFORE the category
matrix (widget_matrix.py) -- an incomplete or nonsensical core profile never
reaches classification (see widget.classify_profile).
"""

import unicodedata

from app.services.widget_schema import StudentProfilePayload, ThresholdCheckResult


def _contains_letter(value: str) -> bool:
    # str.isalpha() is Unicode-aware per character -- this correctly accepts
    # any script (Bengali, Arabic, Chinese, ...), not just A-Z, since nothing
    # here should assume English-alphabet-only input.
    return any(ch.isalpha() for ch in value)


def _check_free_text(
    problems: list[str], field_name: str, value: str | None, *, require_letter: bool
) -> None:
    """Shared rule for every free-text field: None means "not provided" and
    is always fine (these are optional except the three required fields,
    which are checked separately above); a PROVIDED value must be non-blank
    after stripping, and -- except for intake_preference, where a bare year
    like "2026" is a legitimate if incomplete answer -- must contain at
    least one letter, catching garbage/nonsense Pydantic's type system
    alone can't (a whitespace-only or all-digit string is still a valid
    non-None `str`)."""
    if value is None:
        return
    if not value.strip():
        problems.append(f"{field_name} is blank")
    elif require_letter and not _contains_letter(value):
        problems.append(f"{field_name} must contain at least one letter")


_VOWELS = frozenset("aeiou")


def _base_letters_lower(text: str) -> str:
    """NFD-decomposes accented characters (e.g. 'é' -> 'e' + a combining
    acute mark) and strips the combining marks, so an accented real name
    still has its vowels recognized as vowels by _looks_like_gibberish
    below -- this must not misfire on real names just because they carry
    a diacritic."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _looks_like_gibberish(token: str) -> bool:
    """Real-language sanity check (roadmap.md §9.17), deliberately narrow:
    a real word or name of 4+ letters with ZERO vowels, or ZERO
    consonants, is vanishingly rare in any Latin-script language -- this
    reliably catches keyboard-mash like "bdsfh" (zero vowels) or an
    all-vowel string (zero consonants), with near-zero false-positive
    risk on real short words/acronyms (which this check exempts by
    requiring 4+ letters). Does NOT catch subtler scrambles that mix
    vowels and consonants but still aren't real words (e.g. "DFASDFA",
    "DASG", "hdghseee") -- a real, known, accepted gap for this pass, not
    an oversight; see §9.17 for why a stricter rule risks flagging real
    words (a real English word can have a 5-consonant run, e.g.
    "strengths"). §9.17 also covers the complementary LLM-based check
    (matching_ranking.py's data_quality_note) added specifically to
    catch what this regex can't.

    Latin-script only, by design: the a/e/i/o/u vowel concept this check
    is built on has no meaning for a non-Latin script (Bengali, Arabic,
    Chinese, ...) -- applying it there would misfire on every real
    non-Latin word, a real risk for this system's actual student
    population (confirmed real, existing test: previous_major accepts
    Bengali script). Any token containing a non-Latin letter (after NFD
    strips diacritics, so an accented Latin name like "José" still
    qualifies as Latin-script) is exempted entirely, same "don't guess
    when a check doesn't meaningfully apply" discipline this codebase
    already uses for ambiguous-scale CGPA comparisons."""
    letters = [ch for ch in _base_letters_lower(token) if ch.isalpha()]
    if len(letters) < 4:
        return False
    if not all("a" <= ch <= "z" for ch in letters):
        return False
    has_vowel = any(ch in _VOWELS for ch in letters)
    has_consonant = any(ch not in _VOWELS for ch in letters)
    return not (has_vowel and has_consonant)


def _check_not_gibberish(problems: list[str], field_name: str, value: str | None) -> None:
    """Applied only to fields prone to random/careless typing where a
    plausible real value is expected (name, previous_major, desired_course
    -- see check_minimum_threshold below) -- NOT every free-text field.
    Checked per whitespace-separated token, so a single garbled word inside
    an otherwise-real multi-word value (e.g. "Computer Scxyz") is still
    caught. Reports only the first gibberish token found -- one clear
    problem message is enough for the student to act on."""
    if value is None:
        return
    for token in value.split():
        if _looks_like_gibberish(token):
            problems.append(
                f'{field_name} contains "{token}", which doesn\'t look like a real word -- '
                "please check and re-enter"
            )
            return


def check_minimum_threshold(profile: StudentProfilePayload) -> ThresholdCheckResult:
    """Sanity-checks the core academic fields in ways Pydantic's type
    system alone can't: a whitespace-only string is still a valid `str`,
    and a cgpa of 9 is still a valid `float` even against a 4.0 scale.
    cgpa and grade_descriptor are each optional, but not BOTH -- a
    qualitative-only grading system (UK Honours classes, Masters
    Distinction/Merit/Pass) satisfies the grade requirement just as well
    as a numeric one; only their joint absence is a problem. Runs BEFORE
    the category matrix -- an incomplete or nonsensical core profile
    never reaches classification."""
    problems: list[str] = []
    _check_free_text(problems, "name", profile.name, require_letter=True)
    _check_not_gibberish(problems, "name", profile.name)
    _check_free_text(problems, "previous_major", profile.previous_major, require_letter=True)
    _check_not_gibberish(problems, "previous_major", profile.previous_major)
    _check_free_text(
        problems, "previous_degree_level", profile.previous_degree_level, require_letter=True
    )
    _check_free_text(
        problems, "desired_degree_level", profile.desired_degree_level, require_letter=True
    )
    if profile.cgpa is None:
        if not profile.grade_descriptor:
            problems.append("either a CGPA/GPA or a grade descriptor is required")
    elif not (0 <= profile.cgpa <= profile.cgpa_scale):
        problems.append(f"cgpa {profile.cgpa} is out of range for a {profile.cgpa_scale} scale")
    _check_free_text(problems, "grade_descriptor", profile.grade_descriptor, require_letter=True)
    _check_free_text(problems, "desired_course", profile.desired_course, require_letter=True)
    _check_not_gibberish(problems, "desired_course", profile.desired_course)
    _check_free_text(problems, "intake_preference", profile.intake_preference, require_letter=False)
    _check_free_text(problems, "nationality", profile.nationality, require_letter=True)
    _check_free_text(
        problems,
        "current_residence_country",
        profile.current_residence_country,
        require_letter=True,
    )
    if profile.work_experience is not None:
        _check_free_text(
            problems, "work_experience.field", profile.work_experience.field, require_letter=True
        )
    return ThresholdCheckResult(passed=not problems, problems=problems)
