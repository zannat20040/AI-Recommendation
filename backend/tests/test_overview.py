"""Read-model tests for the admin UI's pending-field visibility fix.

Before migration c4d8f26b91a3, the detail page only ever looked at the
single newest university_metadata_staging row (`ORDER BY id DESC LIMIT 1`),
so an older still-pending field could silently vanish from view the moment
any newer row -- for a completely different field -- was inserted. The fixed
query has no such restriction: every pending (unapplied, unsuperseded)
field-row surfaces, regardless of insertion order.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from app.services import overview, university_detail

_METADATA_ROW = SimpleNamespace(
    _mapping={
        "master_university_id": "uni-x",
        "university_name": "University of X",
        "country": None,
        "min_ielts_required": None,
        "min_pte_required": None,
        "min_ielts_equivalent_required": None,
        "min_cgpa_required": None,
        "moi_allowed": None,
        "ielts_equivalent_allowed": None,
        "average_tuition_fee_annual_gbp": None,
        "average_living_cost_annual_gbp": None,
        "scholarship_available": None,
        "max_study_gap_years": None,
        "available_intakes": None,
        "available_degrees": None,
        "last_updated": datetime(2026, 7, 23),
    }
)


class _Result:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> "_Result":
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalar_one(self) -> Any:
        # excel_chunks_live's COUNT(*) query -- unconfigured (the default,
        # empty _Result) means "0 live excel chunks" for every existing test
        # here, none of which are about excel data.
        return self._rows[0] if self._rows else 0


class _DetailEngine:
    """Dispatches by statement identity; anything not configured defaults to
    an empty result -- only the pending-fields query is under test here."""

    def __init__(self, results: dict[Any, _Result]) -> None:
        self._results = results

    def connect(self) -> Any:
        results = self._results

        class _Ctx:
            async def __aenter__(self) -> Any:
                class _Conn:
                    async def execute(
                        self, stmt: Any, params: dict[str, Any] | None = None
                    ) -> _Result:
                        return results.get(stmt, _Result())

                return _Conn()

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
                pass

        return _Ctx()


def test_detail_surfaces_an_older_pending_field_alongside_a_newer_unrelated_one() -> None:
    # id 10 (older): min_ielts_required, still pending.
    # id 11 (newer): a completely different field, average_tuition_fee_annual_gbp,
    # also still pending. Storing id 11 must not have hidden id 10.
    pending_rows = [
        {
            "id": 10,
            "field_name": "min_ielts_required",
            "proposed_changes": {"current": 6.0, "proposed": 6.5},
            "model_used": "gemini-3.1-flash-lite",
            "created_at": datetime(2026, 7, 20),
        },
        {
            "id": 11,
            "field_name": "average_tuition_fee_annual_gbp",
            "proposed_changes": {"current": None, "proposed": 15000},
            "model_used": "gemini-3.1-flash-lite",
            "created_at": datetime(2026, 7, 22),
        },
    ]
    engine = _DetailEngine(
        {
            university_detail._SELECT_METADATA_ROW: _Result([_METADATA_ROW]),
            university_detail._SELECT_PENDING_DELTA_FIELDS: _Result(pending_rows),
        }
    )

    detail = asyncio.run(university_detail.get_university_detail(engine, "uni-x"))  # type: ignore[arg-type]

    field_names = {field.field_name for field in detail.pending_delta_fields}
    assert field_names == {"min_ielts_required", "average_tuition_fee_annual_gbp"}
    assert len(detail.pending_delta_fields) == 2  # the older row did not disappear
    assert detail.latest_delta_check_error is None


def test_list_summary_pending_field_count_reflects_all_pending_fields_not_just_newest() -> None:
    engine = _DetailEngine(
        {
            overview._SELECT_ALL_UNIVERSITIES: _Result(
                [
                    SimpleNamespace(
                        master_university_id="uni-x",
                        university_name="University of X",
                        country=None,
                        last_updated=datetime(2026, 7, 23),
                    )
                ]
            ),
            overview._PENDING_FIELD_COUNTS_BY_UNIVERSITY: _Result(
                [SimpleNamespace(master_university_id="uni-x", pending_count=2)]
            ),
        }
    )

    summaries = asyncio.run(overview.list_universities(engine))  # type: ignore[arg-type]

    assert summaries[0].pending_field_count == 2  # both fields counted, not just the newest
    assert summaries[0].delta_check_failed is False


def test_list_summary_courses_pending_scrape_counts_real_rows() -> None:
    engine = _DetailEngine(
        {
            overview._SELECT_ALL_UNIVERSITIES: _Result(
                [
                    SimpleNamespace(
                        master_university_id="uni-x",
                        university_name="University of X",
                        country=None,
                        last_updated=datetime(2026, 7, 23),
                    )
                ]
            ),
            overview._PENDING_SCRAPE_COUNTS_BY_UNIVERSITY: _Result(
                [SimpleNamespace(master_university_id="uni-x", pending_count=3)]
            ),
        }
    )

    summaries = asyncio.run(overview.list_universities(engine))  # type: ignore[arg-type]

    assert summaries[0].courses_pending_scrape == 3


def test_list_summary_courses_pending_scrape_defaults_to_zero() -> None:
    engine = _DetailEngine(
        {
            overview._SELECT_ALL_UNIVERSITIES: _Result(
                [
                    SimpleNamespace(
                        master_university_id="uni-x",
                        university_name="University of X",
                        country=None,
                        last_updated=datetime(2026, 7, 23),
                    )
                ]
            ),
        }
    )

    summaries = asyncio.run(overview.list_universities(engine))  # type: ignore[arg-type]

    assert summaries[0].courses_pending_scrape == 0


def test_detail_surfaces_live_excel_chunk_count() -> None:
    engine = _DetailEngine(
        {
            university_detail._SELECT_METADATA_ROW: _Result([_METADATA_ROW]),
            university_detail._COUNT_LIVE_EXCEL_CHUNKS: _Result([3]),
        }
    )

    detail = asyncio.run(university_detail.get_university_detail(engine, "uni-x"))  # type: ignore[arg-type]

    assert detail.excel_chunks_live == 3


def test_detail_excel_chunk_count_defaults_to_zero() -> None:
    engine = _DetailEngine({university_detail._SELECT_METADATA_ROW: _Result([_METADATA_ROW])})

    detail = asyncio.run(university_detail.get_university_detail(engine, "uni-x"))  # type: ignore[arg-type]

    assert detail.excel_chunks_live == 0


def test_list_summary_carries_course_and_paste_counts() -> None:
    engine = _DetailEngine(
        {
            overview._SELECT_ALL_UNIVERSITIES: _Result(
                [
                    SimpleNamespace(
                        master_university_id="uni-x",
                        university_name="University of X",
                        country=None,
                        last_updated=datetime(2026, 7, 23),
                    )
                ]
            ),
            overview._COURSE_COUNTS_BY_UNIVERSITY: _Result(
                [SimpleNamespace(master_university_id="uni-x", n=12)]
            ),
            overview._NEEDS_PASTE_BY_UNIVERSITY: _Result(
                [SimpleNamespace(master_university_id="uni-x", n=3)]
            ),
        }
    )

    summary = asyncio.run(overview.list_universities(engine))[0]  # type: ignore[arg-type]

    assert (summary.course_count, summary.pages_needing_paste) == (12, 3)
