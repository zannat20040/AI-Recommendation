"""Combined hard filter -- country/budget/CGPA/IELTS predicates are shared
between the alumni-candidate query (joined through the alumni's admitting
university) and the university-fallback query (queried directly);
nationality/residence and the defensive value-range exclusion are alumni-
row-specific, with no university-side equivalent. Built dynamically
(mirrors universities.py's update_requirements() -- the only existing
precedent for "iterate optional fields, build a predicate list" in this
codebase) rather than one static query with a sentinel flag per optional
dimension. Every actual VALUE still goes through a bound param; only which
predicates to include is dynamic, so this is not string-interpolation-of-
user-input.

Also covers the 3rd matching tier (docs/roadmap.md §9.15) -- same hard-
filter shape, restricted to app/services/approved_corpus.py's real,
counsellor-approved precedent rows instead of real alumni outcomes."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.widget import StudentProfilePayload


def _fixed_constraint_predicates(
    student: StudentProfilePayload, alias: str, *, include_budget: bool = True
) -> tuple[list[str], dict[str, object]]:
    """Country/visa/budget/MOI -- real constraints that more study/test prep
    can't change (a country preference or a past visa rejection), plus
    budget. Split out from the academic half below (Sprint 9.5 near-miss
    work) specifically so near-miss discovery can keep country/visa/MOI as
    hard exclusions while relaxing the academic predicates into gap
    computations. include_budget=False is for near-miss discovery only: a
    university over the student's stated budget is then surfaced with a
    real, computed budget gap (matching_near_miss._budget_gap) instead of
    being silently excluded -- every normal matching path keeps the default
    True, so a real match is still always within budget.

    MOI (2026-10): a student with no English test who says their prior
    education was fully in English (the "waived" signal) or that they hold an
    accepted Medium of Instruction letter has nothing but that proof to
    offer, so a university that explicitly does NOT accept MOI
    (moi_allowed = FALSE) is excluded. NULL (never confirmed) passes, same
    convention as every other predicate here. A student who is neither
    (Category B's "conditional admission pathway") gets no MOI predicate --
    nothing on the university side records which universities run such a
    pathway, so there is nothing real to filter on."""
    predicates: list[str] = []
    params: dict[str, object] = {}

    if student.preferred_countries:
        predicates.append(
            f"({alias}.country IS NULL OR "
            f"LOWER(TRIM({alias}.country)) = ANY(CAST(:preferred_countries AS TEXT[])))"
        )
        params["preferred_countries"] = [c.lower().strip() for c in student.preferred_countries]

    if student.visa_rejection_history:
        predicates.append(
            f"({alias}.country IS NULL OR "
            f"LOWER(TRIM({alias}.country)) != ALL(CAST(:rejected_countries AS TEXT[])))"
        )
        params["rejected_countries"] = [c.lower().strip() for c in student.visa_rejection_history]

    if include_budget and student.budget_annual_gbp is not None:
        predicates.append(
            f"({alias}.average_tuition_fee_annual_gbp IS NULL "
            f"OR {alias}.average_tuition_fee_annual_gbp <= :budget)"
        )
        params["budget"] = student.budget_annual_gbp

    if student.english_test is None and (
        student.previous_education_fully_english or student.moi_accepted
    ):
        predicates.append(f"({alias}.moi_allowed IS NULL OR {alias}.moi_allowed = TRUE)")

    return predicates, params


def _academic_requirement_predicates(
    student: StudentProfilePayload, alias: str
) -> tuple[list[str], dict[str, object]]:
    """CGPA/IELTS -- real, improvable-by-the-student academic bars (a near-
    miss university can fail these and still be worth showing, with the real
    gap surfaced, unlike the fixed constraints above)."""
    predicates: list[str] = []
    params: dict[str, object] = {}

    # CGPA: min_cgpa_required has no recorded scale (universities.py's own
    # _check_requirement_ranges comment: real values span 4.0/5.0/10.0/100-
    # point scales with nothing marking which). A value <=10 is ambiguous --
    # guessing which scale it's on risks silently wrong-filtering either
    # direction, so that case is treated as "unconfirmed, don't filter,"
    # the same NULL-semantics convention as everywhere else here, just
    # triggered by ambiguity instead of a literal NULL. Only a value >10
    # (unambiguously a percentage/100-point scale) is ever compared.
    if student.cgpa is not None:
        predicates.append(
            f"({alias}.min_cgpa_required IS NULL OR {alias}.min_cgpa_required <= 10 "
            "OR :student_cgpa_pct >= " + f"{alias}.min_cgpa_required)"
        )
        params["student_cgpa_pct"] = (student.cgpa / student.cgpa_scale) * 100

    # IELTS: only comparable when the student's own test IS ielts -- no
    # cross-test conversion table exists in this codebase (that's exactly
    # why min_ielts_equivalent_required is its own separate field, not a
    # PTE/TOEFL -> IELTS converter). Deliberate, same convention the
    # near-miss gap computation below reuses: never infer a cross-test
    # equivalence (IELTS-vs-PTE-required, or vice versa) -- if the
    # student's test type doesn't match the field being checked, that
    # dimension is simply not evaluated, not guessed at.
    if student.english_test is not None and student.english_test.test_type == "ielts":
        predicates.append(
            f"({alias}.min_ielts_required IS NULL "
            f"OR :student_ielts_score >= {alias}.min_ielts_required)"
        )
        params["student_ielts_score"] = student.english_test.score

    return predicates, params


def _university_requirement_predicates(
    student: StudentProfilePayload, alias: str
) -> tuple[list[str], dict[str, object]]:
    """Country/budget/CGPA/IELTS combined -- comparable against ANY
    university_metadata-aliased table, so this is reused for both the
    alumni-joined query and the direct fallback query. NULL semantics
    throughout match the existing codebase-wide convention (docs/schema.sql's
    own comment on these fields): NULL/unconfirmed means "don't filter on
    this dimension," never a real threshold of zero. Composed from
    _fixed_constraint_predicates + _academic_requirement_predicates -- see
    each for why they're split (near-miss discovery uses only the fixed
    half)."""
    fixed_predicates, fixed_params = _fixed_constraint_predicates(student, alias)
    academic_predicates, academic_params = _academic_requirement_predicates(student, alias)
    return fixed_predicates + academic_predicates, {**fixed_params, **academic_params}


def _alumni_row_predicates(student: StudentProfilePayload) -> tuple[list[str], dict[str, object]]:
    """Alumni-row-specific predicates: the defensive CGPA/English-score
    range exclusion (nothing gates these at write time today, unlike
    university requirement fields or the student's own profile -- Stage 1's
    check_minimum_threshold() already gates the student side before this
    module ever runs) and the residence confirmed-mismatch exclusion (both
    sides must be non-null AND differ to exclude -- either side NULL means
    "unknown, don't filter," matching the same convention as every other
    dimension here; most existing alumni rows predate this field,
    2026-07-28, so a strict "require non-null match" would have excluded
    most of the pool by data-sparsity accident, not a real signal).

    Nationality is deliberately NOT an SQL equality any more: the student
    types a country name ("Bangladesh") while a passport-derived alumni
    value is usually the demonym ("Bangladeshi"), so a plain equality
    silently excluded the very alumnus who matched. It is compared in
    Python by nationality_compatible() once the rows come back."""
    predicates = [
        # required to scope this alumni's grounding-chunk search
        "ap.master_university_id IS NOT NULL",
        "(ap.alumni_cgpa IS NULL OR ap.alumni_cgpa BETWEEN 0 AND 100)",
        "(ap.alumni_english_test_score IS NULL OR ("
        "(ap.alumni_english_test_type = 'ielts' AND "
        "ap.alumni_english_test_score BETWEEN 0 AND 9) OR "
        "(ap.alumni_english_test_type = 'pte' AND "
        "ap.alumni_english_test_score BETWEEN 10 AND 90) OR "
        "(ap.alumni_english_test_type = 'toefl' AND "
        "ap.alumni_english_test_score BETWEEN 0 AND 120) OR "
        "ap.alumni_english_test_type = 'other'))",
    ]
    params: dict[str, object] = {}

    if student.current_residence_country:
        predicates.append(
            "(ap.alumni_current_residence_country IS NULL "
            "OR LOWER(TRIM(ap.alumni_current_residence_country)) = :student_residence)"
        )
        params["student_residence"] = student.current_residence_country.lower().strip()

    return predicates, params


# Irregular country -> demonym pairs the suffix rule below cannot derive.
_NATIONALITY_ALIASES: dict[str, str] = {
    "chinese": "china",
    "filipino": "philippines",
    "philippine": "philippines",
    "british": "united kingdom",
    "english": "united kingdom",
    "american": "united states",
    "dutch": "netherlands",
    "german": "germany",
    "french": "france",
    "spanish": "spain",
    "irish": "ireland",
    "italian": "italy",
    "turkish": "turkey",
    "thai": "thailand",
    "swiss": "switzerland",
    "greek": "greece",
    "polish": "poland",
    "danish": "denmark",
    "swedish": "sweden",
    "finnish": "finland",
    "vietnamese": "vietnam",
    "burmese": "myanmar",
    "emirati": "united arab emirates",
    "saudi": "saudi arabia",
    "nepalese": "nepal",
    "sri lankan": "sri lanka",
}
_DEMONYM_SUFFIXES = {"i", "n", "an", "ian", "ean"}


def _nationality_key(value: str) -> str:
    key = " ".join(value.lower().replace("-", " ").split()).removeprefix("the ")
    return _NATIONALITY_ALIASES.get(key, key)


def nationality_compatible(student_value: str | None, other_value: str | None) -> bool:
    """False only when both nationalities are known AND clearly different.
    "Bangladesh" and "Bangladeshi", "India" and "Indian", "China" and
    "Chinese" are the same place. A plain demonym rule, not fuzzy matching:
    one name is the other plus a short demonym ending, or a listed irregular
    pair -- so "Niger" and "Nigeria" stay different."""
    if not student_value or not other_value:
        return True
    a, b = _nationality_key(student_value), _nationality_key(other_value)
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return long.startswith(short) and long[len(short) :] in _DEMONYM_SUFFIXES


def alumnus_meets_current_requirements(
    alumni_cgpa: float | None,
    alumni_english_test_type: str | None,
    alumni_english_test_score: float | None,
    min_cgpa_required: float | None,
    min_ielts_required: float | None,
    min_pte_required: int | None,
) -> bool | None:
    """Whether THIS alumnus's own stated CGPA/English score would still
    clear the university's CURRENT requirement minimums -- real gap
    (2026-10): an alumnus's own numbers were true when they applied, but a
    university's requirements can tighten later (scrape+cutover, or a
    manual edit), leaving their story a misleading guarantee for today's
    applicant even though the alumni record itself was never wrong when
    it was written.

    None (unknown, never guessed at) when nothing is evaluable on either
    dimension -- same NULL-semantics convention as every predicate in this
    module. CGPA is only ever compared when BOTH sides are unambiguously
    percentage-scale (>10) -- see _academic_requirement_predicates' own
    comment on why min_cgpa_required's scale can't otherwise be trusted;
    alumni_cgpa has the exact same real-world ambiguity (no recorded
    scale), so the same discipline applies here. English is compared only
    when the alumnus's own recorded test type has a directly comparable
    university minimum field (ielts -> min_ielts_required, pte ->
    min_pte_required) -- toefl/other have no such field in this schema, so
    that dimension is left unevaluated for those rows rather than guessed
    at via a cross-test conversion (same convention
    _academic_requirement_predicates itself already holds to for the
    student side).

    Returns False if EITHER evaluable dimension falls short; True only
    when at least one dimension was evaluable and none fell short."""
    evaluated = False
    meets = True

    if (
        alumni_cgpa is not None
        and min_cgpa_required is not None
        and alumni_cgpa > 10
        and min_cgpa_required > 10
    ):
        evaluated = True
        if alumni_cgpa < min_cgpa_required:
            meets = False

    if alumni_english_test_score is not None:
        required = (
            min_ielts_required
            if alumni_english_test_type == "ielts"
            else min_pte_required if alumni_english_test_type == "pte" else None
        )
        if required is not None:
            evaluated = True
            if alumni_english_test_score < required:
                meets = False

    return meets if evaluated else None


async def _hard_filter_alumni_candidates(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[
    str,
    tuple[str, str, str | None, bool | None, float | None, str | None, str | None, float | None],
]:
    """Returns {alumni_id: (master_university_id, university_name, apply_url,
    scholarship_available, alumni_cgpa, alumni_grade_descriptor,
    alumni_english_test_type, alumni_english_test_score)} for every
    candidate passing the combined filter and currently
    pinecone_status='synced' (an 'orphaned' row has no live vector to
    similarity-match against yet -- confirmed nothing existing checks this
    at read time). master_university_id/university_name/apply_url/
    scholarship_available are returned alongside the id (not just
    alumni_id) because the alumni Pinecone index's metadata holds ONLY
    alumni_id (CLAUDE.md) -- the admitting university has to come from here,
    there's nowhere else to get it once Pinecone returns a match. These cost
    nothing extra to read here -- university_metadata is already joined for
    the hard filter itself.

    2026-10 real fix: a row is EXCLUDED here entirely (never reaches the
    caller as a candidate at all) when alumnus_meets_current_requirements()
    explicitly returns False -- this alumnus's own stated CGPA/English score
    no longer clears the university's CURRENT requirement minimum. Simpler
    than the first version of this fix (which hedged with an LLM caveat
    instead): a university's requirement changing is a real fact, not a
    judgment call the model should soften -- stale evidence just shouldn't
    be served as a match at all. None (not evaluable, never guessed at)
    does NOT exclude -- same NULL-semantics convention as every other
    predicate in this module ("don't know" is never treated as "fails").
    The admin-facing "Below current requirement" badge (app.services.
    alumni._check_alumnus_meets_current_requirements) is the only other
    place this same check runs, so staff can still see and clean up a
    profile that's silently stopped being served here.

    Fix 2 (2026-07-31, real trust/safety refinement): alumni_cgpa/
    alumni_grade_descriptor/alumni_english_test_type/alumni_english_test_score
    are new here -- _build_alumni_candidates needs them to compute a REAL
    student-vs-alumnus closeness check (see _alumni_meets_threshold below)
    instead of the previous unconditional meets_threshold=True. Already
    real/valid by the time they reach here -- _alumni_row_predicates' own
    defensive BETWEEN 0 AND 100 (cgpa) / per-test-type range check (English
    score) already excludes a garbage value at the SQL level; only
    presence/closeness is decided in Python."""
    uni_predicates, uni_params = _university_requirement_predicates(student, alias="um")
    alumni_predicates, alumni_params = _alumni_row_predicates(student)
    predicates = ["ap.pinecone_status = 'synced'", *alumni_predicates, *uni_predicates]
    params = {**alumni_params, **uni_params}
    sql = text(f"""
        SELECT ap.alumni_id, ap.master_university_id, um.university_name, um.apply_url,
               um.scholarship_available, ap.alumni_cgpa, ap.alumni_grade_descriptor,
               ap.alumni_english_test_type, ap.alumni_english_test_score,
               ap.alumni_nationality,
               um.min_cgpa_required, um.min_ielts_required, um.min_pte_required
        FROM alumni_profiles ap
        JOIN university_metadata um ON um.master_university_id = ap.master_university_id
        WHERE {" AND ".join(predicates)}
        """)
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    candidates: dict[
        str,
        tuple[
            str, str, str | None, bool | None, float | None, str | None, str | None, float | None
        ],
    ] = {}
    for row in rows:
        if not nationality_compatible(student.nationality, row.alumni_nationality):
            continue
        if (
            alumnus_meets_current_requirements(
                row.alumni_cgpa,
                row.alumni_english_test_type,
                row.alumni_english_test_score,
                row.min_cgpa_required,
                row.min_ielts_required,
                row.min_pte_required,
            )
            is False
        ):
            continue
        candidates[row.alumni_id] = (
            row.master_university_id,
            row.university_name,
            row.apply_url,
            row.scholarship_available,
            row.alumni_cgpa,
            row.alumni_grade_descriptor,
            row.alumni_english_test_type,
            row.alumni_english_test_score,
        )
    return candidates


async def _hard_filter_universities(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[str, tuple[str, str | None, bool | None]]:
    """Fallback-path filter: university_metadata directly, no alumni join --
    same shared requirement predicates, minus the alumni-specific
    dimensions (defensive value exclusion, nationality/residence), which
    have no university-side equivalent. Returns {master_university_id:
    (university_name, apply_url, scholarship_available)} -- same zero-extra-
    query reasoning as _hard_filter_alumni_candidates above."""
    predicates, params = _university_requirement_predicates(student, alias="um")
    where = " AND ".join(predicates) if predicates else "TRUE"
    sql = text(
        f"SELECT um.master_university_id, um.university_name, um.apply_url, "
        f"um.scholarship_available FROM university_metadata um WHERE {where}"
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.master_university_id: (row.university_name, row.apply_url, row.scholarship_available)
        for row in rows
    }


def _approved_recommendation_row_predicates(
    student: StudentProfilePayload,
) -> tuple[list[str], dict[str, object]]:
    """Mirrors _alumni_row_predicates exactly (defensive value-range
    exclusion + optional residence confirmed-mismatch exclusion; nationality
    is compared in Python, see there) -- no master_university_id-not-null check needed here
    (unlike alumni_profiles, this table's own NOT NULL constraint already
    guarantees it, since every row is written FROM a specific approved
    candidate university, never a bare profile with no outcome yet)."""
    predicates = [
        "(ar.cgpa_percentage IS NULL OR ar.cgpa_percentage BETWEEN 0 AND 100)",
        "(ar.english_test_score IS NULL OR ("
        "(ar.english_test_type = 'ielts' AND ar.english_test_score BETWEEN 0 AND 9) OR "
        "(ar.english_test_type = 'pte' AND ar.english_test_score BETWEEN 10 AND 90) OR "
        "(ar.english_test_type = 'toefl' AND ar.english_test_score BETWEEN 0 AND 120) OR "
        "ar.english_test_type = 'other'))",
    ]
    params: dict[str, object] = {}

    if student.current_residence_country:
        predicates.append(
            "(ar.current_residence_country IS NULL "
            "OR LOWER(TRIM(ar.current_residence_country)) = :student_residence)"
        )
        params["student_residence"] = student.current_residence_country.lower().strip()

    return predicates, params


async def _hard_filter_approved_recommendations(
    engine: AsyncEngine, student: StudentProfilePayload
) -> dict[
    str,
    tuple[str, str, str | None, bool | None, float | None, str | None, str | None, float | None],
]:
    """Returns {corpus_id: (master_university_id, university_name, apply_url,
    scholarship_available, cgpa_percentage, grade_descriptor,
    english_test_type, english_test_score)} -- deliberately the SAME shape
    as _hard_filter_alumni_candidates, so meets_threshold below can reuse
    the exact same real closeness-check functions the alumni tier already
    uses. Only currently pinecone_status='synced' rows qualify (same
    "orphaned = no live vector to match against, or since-disavowed by a
    later flag" gate as alumni_profiles)."""
    uni_predicates, uni_params = _university_requirement_predicates(student, alias="um")
    corpus_predicates, corpus_params = _approved_recommendation_row_predicates(student)
    predicates = ["ar.pinecone_status = 'synced'", *corpus_predicates, *uni_predicates]
    params = {**corpus_params, **uni_params}
    sql = text(f"""
        SELECT ar.id, ar.master_university_id, um.university_name, um.apply_url,
               um.scholarship_available, ar.cgpa_percentage, ar.grade_descriptor,
               ar.english_test_type, ar.english_test_score, ar.nationality
        FROM approved_recommendations ar
        JOIN university_metadata um ON um.master_university_id = ar.master_university_id
        WHERE {" AND ".join(predicates)}
        """)
    async with engine.connect() as conn:
        rows = (await conn.execute(sql, params)).all()
    return {
        row.id: (
            row.master_university_id,
            row.university_name,
            row.apply_url,
            row.scholarship_available,
            row.cgpa_percentage,
            row.grade_descriptor,
            row.english_test_type,
            row.english_test_score,
        )
        for row in rows
        if nationality_compatible(student.nationality, row.nationality)
    }
