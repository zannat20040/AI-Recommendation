"""scripts/import_excel_universities.py: idempotent resume across a daily
quota ceiling, and return_exceptions=True's unexpected-error handling."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from import_excel_universities import load_prior_results, run_import, write_report  # noqa: E402

from app.services.excel_import import ImportRowResult  # noqa: E402


def test_load_prior_results_returns_empty_list_when_file_missing(tmp_path) -> None:
    assert load_prior_results(str(tmp_path / "does-not-exist.json")) == []


def test_load_prior_results_reads_real_file(tmp_path) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps([{"source_slug": "uni-a", "outcome": "imported"}]), encoding="utf-8")

    assert load_prior_results(str(path)) == [{"source_slug": "uni-a", "outcome": "imported"}]


def _patch_common(monkeypatch: pytest.MonkeyPatch, rows: list[dict], import_outcomes: dict) -> list:
    """rows: the full parse_excel_rows() result. import_outcomes: source_slug
    -> ImportRowResult | Exception, dispatched by fake import_one_row."""
    processed_slugs: list[str] = []

    def fake_parse_excel_rows(path: str) -> list[dict]:
        return rows

    async def fake_import_one_row(engine, settings, redis, llm, row):
        processed_slugs.append(row["source_slug"])
        outcome = import_outcomes[row["source_slug"]]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    class _FakeRedis:
        @classmethod
        def from_url(cls, url):
            return cls()

        async def aclose(self):
            pass

    class _FakeEngine:
        async def dispose(self):
            pass

    monkeypatch.setattr("import_excel_universities.parse_excel_rows", fake_parse_excel_rows)
    monkeypatch.setattr("import_excel_universities.import_one_row", fake_import_one_row)
    monkeypatch.setattr(
        "import_excel_universities.create_async_engine", lambda *a, **kw: _FakeEngine()
    )
    monkeypatch.setattr("import_excel_universities.Redis", _FakeRedis)
    monkeypatch.setattr("import_excel_universities.get_structured_llm", lambda settings: object())
    return processed_slugs


def test_run_import_skips_already_settled_rows_on_resume(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A prior run's report already has uni-a as 'imported' -- a fresh run
    must not re-process it (no re-billing, no duplicate university)."""
    rows = [{"source_slug": "uni-a"}, {"source_slug": "uni-b"}]
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            [{"source_slug": "uni-a", "outcome": "imported", "master_university_id": "uni-x"}]
        ),
        encoding="utf-8",
    )

    processed = _patch_common(
        monkeypatch,
        rows,
        {
            "uni-b": ImportRowResult(
                source_slug="uni-b", outcome="imported", master_university_id="uni-y"
            )
        },
    )

    results, unexpected = asyncio.run(
        run_import("fake.xlsx", limit=None, report_path=str(report_path))
    )

    assert processed == ["uni-b"]  # uni-a never re-processed
    assert unexpected == 0
    by_slug = {r.source_slug: r for r in results}
    assert by_slug["uni-a"].outcome == "imported"
    assert (
        by_slug["uni-a"].master_university_id == "uni-x"
    )  # prior result carried forward unchanged
    assert by_slug["uni-b"].outcome == "imported"


def test_run_import_retries_a_previously_rate_limited_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """skipped_rate_limited is NOT settled -- a fresh run must retry it."""
    rows = [{"source_slug": "uni-a"}]
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps([{"source_slug": "uni-a", "outcome": "skipped_rate_limited"}]), encoding="utf-8"
    )

    processed = _patch_common(
        monkeypatch,
        rows,
        {
            "uni-a": ImportRowResult(
                source_slug="uni-a", outcome="imported", master_university_id="uni-z"
            )
        },
    )

    results, _unexpected = asyncio.run(
        run_import("fake.xlsx", limit=None, report_path=str(report_path))
    )

    assert processed == ["uni-a"]  # retried, not skipped
    assert results[0].outcome == "imported"  # stale skipped_rate_limited entry superseded


def test_run_import_survives_an_unexpected_exception_without_losing_other_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """return_exceptions=True: one row's genuine bug must not crash the batch
    or lose the other rows' real results."""
    rows = [{"source_slug": "uni-a"}, {"source_slug": "uni-b"}]
    report_path = tmp_path / "report.json"

    _patch_common(
        monkeypatch,
        rows,
        {
            "uni-a": RuntimeError("a real, unexpected bug"),
            "uni-b": ImportRowResult(
                source_slug="uni-b", outcome="imported", master_university_id="uni-y"
            ),
        },
    )

    results, unexpected = asyncio.run(
        run_import("fake.xlsx", limit=None, report_path=str(report_path))
    )

    assert unexpected == 1
    assert len(results) == 1  # only uni-b -- uni-a left unsettled, not fabricated into a result
    assert results[0].source_slug == "uni-b"


def test_write_report_writes_real_json(tmp_path) -> None:
    path = tmp_path / "out.json"
    results = [
        ImportRowResult(source_slug="uni-a", outcome="imported", master_university_id="uni-x")
    ]

    write_report(results, str(path))

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written == [
        {
            "source_slug": "uni-a",
            "outcome": "imported",
            "master_university_id": "uni-x",
            "concern": None,
            "chunks_created": 0,
            "cutover_success": None,
        }
    ]


def test_run_import_persists_after_every_row_not_once_at_the_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The exact bug class this fixes: a single write-at-the-end loses every
    real result if the process stalls/crashes partway through. Confirms
    write_report is actually called once per completed row, not once total."""
    rows = [{"source_slug": "uni-a"}, {"source_slug": "uni-b"}, {"source_slug": "uni-c"}]
    report_path = tmp_path / "report.json"

    _patch_common(
        monkeypatch,
        rows,
        {
            "uni-a": ImportRowResult(source_slug="uni-a", outcome="imported"),
            "uni-b": ImportRowResult(source_slug="uni-b", outcome="skipped_no_content"),
            "uni-c": ImportRowResult(source_slug="uni-c", outcome="skipped_incoherent"),
        },
    )

    write_calls: list[int] = []
    real_write_report = write_report

    def counting_write_report(results, path):
        write_calls.append(len(results))
        real_write_report(results, path)

    monkeypatch.setattr("import_excel_universities.write_report", counting_write_report)

    asyncio.run(run_import("fake.xlsx", limit=None, report_path=str(report_path)))

    # one persist call per completed row, not one call total at the very end
    assert len(write_calls) == 3
    # the file on disk reflects real, complete state after the run
    on_disk = json.loads(report_path.read_text(encoding="utf-8"))
    assert {entry["source_slug"] for entry in on_disk} == {"uni-a", "uni-b", "uni-c"}
