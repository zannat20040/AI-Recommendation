"""General-page facts: what is kept, who it applies to, and how it joins an intake."""

from app.services import course_ingest, general_info
from app.services.courses import IntakeData, IntakeScholarship
from app.services.general_info import CourseRef, Fact, GeneralExtraction, GeneralFact

URL = "https://uni.ac.uk/fees"
PAGE = (
    "International students pay a deposit of £3,000. "
    "The Global Award gives £2,000 to BSc Computer Science students for May 2027. "
    "Home students pay £9,250. Rooms cost £150 per week."
)
COURSES = [
    CourseRef(id=11, course_name="BSc Computer Science", degree_level="BSc"),
    CourseRef(id=12, course_name="MSc Finance", degree_level="MSc"),
]


def _verify(*facts: GeneralFact) -> list[Fact]:
    return general_info.verify_general(URL, PAGE, GeneralExtraction(facts=list(facts)), COURSES)


def _fact(field: str, text: str, **kw: object) -> Fact:
    return Fact(url=URL, field=field, content={"text": text}, quote=text, **kw)


def test_a_fact_must_be_supported_by_the_page() -> None:
    kept = _verify(
        GeneralFact(field="fees", text="Deposit is £3,000.", quote="a deposit of £3,000"),
        GeneralFact(field="fees", text="Deposit is £5,000.", quote="a deposit of £3,000"),
        GeneralFact(field="fees", text="Tuition is fixed.", quote="tuition is fixed"),
        GeneralFact(
            field="fees", text="Pay £9,250.", quote="Home students pay £9,250", audience="home"
        ),
    )
    assert [f.content["text"] for f in kept] == ["Deposit is £3,000."]


def test_scholarship_for_a_named_course_attaches_only_to_it() -> None:
    quote = "The Global Award gives £2,000 to BSc Computer Science students for May 2027"
    (fact,) = _verify(
        GeneralFact(
            field="scholarships",
            text="For BSc Computer Science.",
            quote=quote,
            names_courses=True,
            course_numbers=[1],
            intake_month=5,
            intake_year=2027,
            scholarship_name="Global Award",
            scholarship_amount="£2,000",
        )
    )
    assert fact.course_ids == [11] and fact.attached
    assert general_info.applies(fact, 11, "BSc", 5, 2027)
    assert not general_info.applies(fact, 12, "MSc", 5, 2027)
    assert not general_info.applies(fact, 11, "BSc", 9, 2027)


def test_a_course_we_cannot_match_is_never_attached() -> None:
    (fact,) = _verify(
        GeneralFact(
            field="fees",
            text="Deposit is £3,000.",
            quote="a deposit of £3,000",
            names_courses=True,
            course_numbers=[99],
        )
    )
    assert not fact.attached
    assert not general_info.applies(fact, 11, "BSc", 5, 2027)


def test_compose_adds_once_and_removes_when_the_fact_goes() -> None:
    data = IntakeData(fees="Tuition £15,000.")
    first = general_info.compose(data, {}, [_fact("fees", "Deposit £3,000.")])
    assert first.data.fees == "Tuition £15,000.\nDeposit £3,000."
    provenance = {"fees": {"source": "combined", **first.combined["fees"]}}

    again = general_info.compose(first.data, provenance, [_fact("fees", "Deposit £3,000.")])
    assert again.data == first.data

    gone = general_info.compose(first.data, provenance, [])
    assert gone.data.fees == "Tuition £15,000."
    assert gone.reverted == ["fees"]


def test_course_english_requirement_beats_the_general_one() -> None:
    data = IntakeData(english_requirement="IELTS 6.5")
    out = general_info.compose(data, {}, [_fact("english_requirement", "IELTS 6.0")])
    assert out.data.english_requirement == "IELTS 6.5"
    empty = general_info.compose(IntakeData(), {}, [_fact("english_requirement", "IELTS 6.0")])
    assert empty.data.english_requirement == "IELTS 6.0"


def test_a_field_edited_by_hand_is_left_alone() -> None:
    data = IntakeData(university_accommodation="Typed by hand.")
    out = general_info.compose(
        data,
        {"university_accommodation": {"source": "manual", "locked": True}},
        [_fact("university_accommodation", "Rooms £150.")],
    )
    assert out.data == data


def test_scholarships_are_joined_by_name() -> None:
    data = IntakeData(scholarships=[IntakeScholarship(name="Global Award", amount="£1,000")])
    fact = Fact(
        url=URL,
        field="scholarships",
        content={"name": "global award", "amount": "£2,000"},
        quote="q",
    )
    other = Fact(url=URL, field="scholarships", content={"name": "Sibling Grant"}, quote="q")
    out = general_info.compose(data, {}, [fact, other])
    assert [(s.name, s.amount) for s in out.data.scholarships] == [
        ("Global Award", "£1,000"),
        ("Sibling Grant", None),
    ]


def test_unchanged_course_page_does_not_strip_the_general_lines() -> None:
    stored = IntakeData(fees="Tuition £15,000.\nDeposit £3,000.")
    provenance = {"fees": {"source": "combined", "base": "Tuition £15,000."}}
    same = course_ingest.merge_scraped_data(stored, provenance, IntakeData(fees="Tuition £15,000."))
    assert same.changed == [] and same.data == stored
    new = course_ingest.merge_scraped_data(stored, provenance, IntakeData(fees="Tuition £16,000."))
    assert new.changed == ["fees"] and new.data.fees == "Tuition £16,000."


def test_a_pre_sessional_score_is_never_the_degree_english_requirement() -> None:
    page = "12 Week Pre-Sessional English for students at IELTS 4.5."
    kept = general_info.verify_general(
        URL,
        page,
        GeneralExtraction(
            facts=[GeneralFact(field="english_requirement", text="IELTS 4.5.", quote=page)]
        ),
        COURSES,
    )
    assert kept == []


TERM_PAGE = "Graduate students may start in Fall 2027, Spring 2028 or Summer 2028. Rooms cost £150."


def _terms(*facts: GeneralFact) -> list[Fact]:
    return general_info.verify_general(
        URL, TERM_PAGE, GeneralExtraction(facts=list(facts)), COURSES
    )


def _start(term: str | None, year: int | None, quote: str = "start in Fall 2027") -> GeneralFact:
    return GeneralFact(
        field="start_terms", text=f"{term} {year}", quote=quote, term=term, intake_year=year
    )


def test_a_start_term_is_kept_only_when_the_page_names_the_term_and_year() -> None:
    kept = _terms(
        _start("fall", 2027),
        _start("winter", 2027),  # the page never says winter
        _start("fall", 2031),  # nor this year
        _start("autumn", 2027),
        _start(None, 2027),
        _start("fall", None),
    )
    assert [(f.content["term"], f.content["year"]) for f in kept] == [("fall", 2027)]


def test_terms_go_to_a_course_that_has_none_and_respect_degree_and_named_courses() -> None:
    def term_fact(term: str, year: int, **kw: object) -> Fact:
        return Fact(
            url=URL,
            field="start_terms",
            content={"text": f"{term} {year}", "term": term, "year": year},
            quote="q",
            **kw,  # type: ignore[arg-type]
        )

    facts = [
        term_fact("spring", 2028),
        term_fact("fall", 2027),
        term_fact("summer", 2028, degree="undergraduate"),
        term_fact("winter", 2028, course_ids=[12]),
    ]
    assert general_info.terms_for_course(facts, 12, "MSc") == [
        ("fall", 2027),
        ("winter", 2028),
        ("spring", 2028),
    ]
    assert general_info.terms_for_course(facts, 11, "BSc") == [
        ("fall", 2027),
        ("spring", 2028),
        ("summer", 2028),
    ]
