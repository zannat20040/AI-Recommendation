import asyncio
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import student_submissions
from app.services.alumni_extraction import DocumentExtraction
from app.services.student_submission_admin import (
    AiResponseNotFoundError,
    CandidateNotFoundError,
    CandidateReviewResponse,
    DocumentNotFoundError,
    LeadListItem,
    LeadListPage,
    LeadStats,
    LeadTabCounts,
    RecordListItem,
    RecordListPage,
    RecordTabCounts,
    SubmissionDetail,
    SubmissionDocumentLocation,
    _parse_ranked_candidates,
)
from app.services.student_submissions import (
    ExtractedFieldsResponse,
    NoDocumentsError,
    ReviewSubmissionRequest,
    SubmissionNotFoundError,
    SubmitDocumentsMetadata,
    SubmitDocumentsResponse,
    UploadTooLargeError,
    submit_documents,
)
from app.services.widget import WidgetSubmissionResponse
from tests.conftest import ADMIN_AUTH_HEADERS

_METADATA_FIELDS = {
    "name": "Jane Doe",
    "email": "jane@example.com",
    "phone": "+1 234 567 8900",
    "desired_degree_level": "masters",
}


def _metadata(**overrides: object) -> SubmitDocumentsMetadata:
    return SubmitDocumentsMetadata(**(_METADATA_FIELDS | overrides))


# ── SubmitDocumentsMetadata: reuses widget.py's validation, doesn't
# reinvent it ──────────────────────────────────────────────


def test_metadata_reuses_phone_validation() -> None:
    with pytest.raises(ValueError):
        _metadata(phone="call me maybe")


def test_metadata_reuses_email_validation() -> None:
    with pytest.raises(ValueError):
        _metadata(email="not-an-email")


def test_metadata_defaults_consent_to_false() -> None:
    assert _metadata().consent_to_contact is False


def test_metadata_cgpa_scale_rejects_an_unrecognized_value() -> None:
    with pytest.raises(ValueError):
        _metadata(cgpa_scale=20.0)


def test_metadata_desired_degree_level_max_length_is_100() -> None:
    with pytest.raises(ValueError):
        _metadata(desired_degree_level="x" * 101)


# ── submit_documents(): the one check that never touches the DB/LLM ──


def test_submit_documents_raises_when_no_files() -> None:
    with pytest.raises(NoDocumentsError):
        asyncio.run(
            submit_documents(
                engine=None,  # type: ignore[arg-type]
                settings=None,  # type: ignore[arg-type]
                redis=None,  # type: ignore[arg-type]
                files=[],
                metadata=_metadata(),
            )
        )


class _StopAfterExtraction(Exception):
    pass


class _StopAtMerge(BaseException):
    """Ends the run at the merge call without it being swallowed as a merge
    failure (submit_documents catches Exception there)."""


def test_submit_documents_reads_files_concurrently_and_keeps_their_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each file's LLM read and its storage upload take 0.3 s apiece. One after
    # the other, three files would need 3 x (0.3 + 0.3) = 1.8 s; concurrently
    # (and with the upload overlapping the read) they finish in well under a
    # second. The merge input must still be in the files' original order.
    merged_order: list[str] = []

    async def slow_extract_profile(llm: object, text: str) -> DocumentExtraction:
        await asyncio.sleep(0.3)
        return DocumentExtraction(document_type="cv")

    async def slow_upload(settings: object, redis: object, filename: str, data: bytes) -> str:
        await asyncio.sleep(0.3)
        return f"crm://{filename}"

    async def capture_merge(llm: object, documents: list[Any]) -> None:
        merged_order.extend(d.original_filename for d in documents)
        raise _StopAtMerge

    monkeypatch.setattr(student_submissions, "extract_document_text", lambda f, d, o: "text")
    monkeypatch.setattr(student_submissions, "get_pdf_ocr", lambda settings: None)
    monkeypatch.setattr(student_submissions, "get_structured_llm", lambda settings: object())
    monkeypatch.setattr(student_submissions, "extract_profile", slow_extract_profile)
    monkeypatch.setattr(student_submissions, "_upload_document", slow_upload)
    monkeypatch.setattr(student_submissions, "merge_documents", capture_merge)

    started = time.monotonic()
    with pytest.raises(_StopAtMerge):
        asyncio.run(
            submit_documents(
                engine=None,  # type: ignore[arg-type]
                settings=None,  # type: ignore[arg-type]
                redis=None,  # type: ignore[arg-type]
                files=[("a.pdf", b"x"), ("b.pdf", b"x"), ("c.pdf", b"x")],
                metadata=_metadata(),
            )
        )
    elapsed = time.monotonic() - started

    assert merged_order == ["a.pdf", "b.pdf", "c.pdf"]
    assert elapsed < 1.2, f"files were processed one after another ({elapsed:.2f}s)"


def test_student_upload_limit_is_25mb_in_total_not_per_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two 12 MB files (24 MB in total) are fine -- a per-file cap would never
    # have been the issue -- but one more byte over 25 MB across ALL files is
    # refused up front, before anything is read, stored, or sent to the LLM.
    extracted: list[str] = []

    def fake_extract(filename: str, data: bytes, pdf_ocr: object) -> str:
        extracted.append(filename)
        return "plain text"

    async def stop(*args: object, **kwargs: object) -> str:
        raise _StopAfterExtraction

    monkeypatch.setattr(student_submissions, "extract_document_text", fake_extract)
    monkeypatch.setattr(student_submissions, "get_pdf_ocr", lambda settings: None)
    monkeypatch.setattr(student_submissions, "get_structured_llm", lambda settings: object())
    monkeypatch.setattr(student_submissions, "_upload_document", stop)

    def run(files: list[tuple[str, bytes]]) -> None:
        asyncio.run(
            submit_documents(
                engine=None,  # type: ignore[arg-type]
                settings=None,  # type: ignore[arg-type]
                redis=None,  # type: ignore[arg-type]
                files=files,
                metadata=_metadata(),
            )
        )

    mb = 1024 * 1024
    with pytest.raises(_StopAfterExtraction):  # reached extraction -> allowed
        run([("a.pdf", b"x" * (12 * mb)), ("b.pdf", b"x" * (12 * mb))])
    assert extracted == ["a.pdf", "b.pdf"]

    extracted.clear()
    with pytest.raises(UploadTooLargeError) as excinfo:
        run([("a.pdf", b"x" * (13 * mb)), ("b.pdf", b"x" * (12 * mb) + b"x")])
    assert extracted == []  # refused before any file was read
    assert "25 MB in total" in str(excinfo.value)


def test_submit_documents_route_maps_an_oversized_upload_to_413(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def too_large(*args: object, **kwargs: object) -> object:
        raise UploadTooLargeError(26 * 1024 * 1024)

    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", too_large)
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-documents",
            files=[("files", ("cv.pdf", b"%PDF-", "application/pdf"))],
            data={"metadata": _metadata().model_dump_json()},
        )
    assert response.status_code == 413
    assert "in total" in response.json()["detail"]


# ── nationality / current_residence_country (roadmap.md 9.8): document-
# derived like visa_rejection_history, additive/nullable throughout ──


def test_extracted_fields_response_defaults_nationality_fields_to_none() -> None:
    extracted = ExtractedFieldsResponse()
    assert extracted.nationality is None
    assert extracted.current_residence_country is None


def test_review_submission_request_accepts_nationality_fields() -> None:
    review = ReviewSubmissionRequest(
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="masters",
        nationality="Bangladeshi",
        current_residence_country="United Kingdom",
        priority="low",
    )
    assert review.nationality == "Bangladeshi"
    assert review.current_residence_country == "United Kingdom"


def test_review_submission_request_defaults_nationality_fields_to_none() -> None:
    review = ReviewSubmissionRequest(
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="masters",
        priority="low",
    )
    assert review.nationality is None
    assert review.current_residence_country is None


# ── scholarship_required (2026-07-31): manual-only, like budget/preferred_
# countries/intake -- never document-extracted (see ExtractedFieldsResponse's
# own field list), distinct from alumni_got_scholarship (an OUTCOME field,
# out of scope here) ──


def test_extracted_fields_response_has_no_scholarship_field() -> None:
    # deliberately NOT document-extractable -- confirms it was never added
    # to the extraction schema by accident
    extracted = ExtractedFieldsResponse()
    assert not hasattr(extracted, "scholarship_required")


def test_submit_documents_metadata_accepts_scholarship_required() -> None:
    metadata = _metadata(scholarship_required=True)
    assert metadata.scholarship_required is True


def test_submit_documents_metadata_defaults_scholarship_required_to_none() -> None:
    metadata = _metadata()
    assert metadata.scholarship_required is None


def test_review_submission_request_accepts_scholarship_required() -> None:
    review = ReviewSubmissionRequest(
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="masters",
        scholarship_required=True,
        priority="low",
    )
    assert review.scholarship_required is True


def test_review_submission_request_defaults_scholarship_required_to_none() -> None:
    review = ReviewSubmissionRequest(
        previous_major="Computer Science",
        previous_degree_level="BSc",
        desired_degree_level="masters",
        priority="low",
    )
    assert review.scholarship_required is None


# ── auth gating: crm/submissions/admin routers all share the same gate ──


def test_crm_route_returns_503_when_secret_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "")
        response = client.get("/crm/submissions/sub-x")
    assert response.status_code == 503


def test_crm_route_returns_401_when_header_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.get("/crm/submissions/sub-x")
    assert response.status_code == 401


def test_crm_route_returns_401_when_secret_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.get("/crm/submissions/sub-x", headers={"X-Shared-Secret": "wrong-guess"})
    assert response.status_code == 401


def test_crm_route_succeeds_with_correct_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_submission(engine: object, submission_id: str) -> SubmissionDetail:
        raise SubmissionNotFoundError(submission_id)  # still exercises the auth gate passing

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.get_submission", fake_get_submission
        )
        response = client.get("/crm/submissions/sub-x", headers={"X-Shared-Secret": "top-secret"})
    assert response.status_code == 404  # not 401 -- proves the secret gate passed


def test_verify_route_shares_the_same_secret_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.patch(
            "/submissions/sub-x/verify",
            json={"counsellor_verified": True},
            headers={"X-Shared-Secret": "wrong"},
        )
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_admin_submissions_route_no_longer_uses_the_shared_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-08-03: admin_submissions_router moved off the shared secret
    # entirely, onto the real per-user RBAC system -- confirms the OLD
    # gate genuinely no longer applies, not just "no header -> 401".
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.get("/admin/submissions", headers={"X-Shared-Secret": "top-secret"})
    assert response.status_code == 401


@pytest.mark.enforce_admin_auth
def test_admin_submissions_route_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/submissions")
    assert response.status_code == 401


# ── admin document download (2026-07-31): real original file, same
# service call and Response shape as crm_get_document above ──


@pytest.mark.enforce_admin_auth
def test_admin_document_route_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system.
    with TestClient(app) as client:
        response = client.get("/admin/submissions/sub-x/documents/doc-x")
    assert response.status_code == 401


def test_admin_get_document_streams_legacy_local_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy local://-stored row (uploaded before the 2026-08-06 R2
    switch) must still stream real bytes exactly as before -- dual-read,
    see get_submission_document_location's own docstring."""

    async def fake_get_document_location(
        engine: object, settings: object, submission_id: str, document_id: str
    ) -> SubmissionDocumentLocation:
        assert submission_id == "sub-x"
        assert document_id == "doc-x"
        return SubmissionDocumentLocation(
            filename="transcript.pdf", data=b"%PDF-1.4 real bytes", media_type="application/pdf"
        )

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.get_submission_document_location",
            fake_get_document_location,
        )
        response = client.get(
            "/admin/submissions/sub-x/documents/doc-x",
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 200
    assert response.content == b"%PDF-1.4 real bytes"
    assert response.headers["content-type"] == "application/pdf"
    assert 'filename="transcript.pdf"' in response.headers["content-disposition"]


def test_admin_get_document_redirects_a_real_r2_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """A real r2://-stored row (2026-08-06 on) redirects to the object's
    own URL rather than proxying bytes through this backend."""

    async def fake_get_document_location(
        engine: object, settings: object, submission_id: str, document_id: str
    ) -> SubmissionDocumentLocation:
        return SubmissionDocumentLocation(
            filename="transcript.pdf",
            redirect_url="https://pub-abc123.r2.dev/uploads/xyz.pdf",
        )

    with TestClient(app, follow_redirects=False) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.get_submission_document_location",
            fake_get_document_location,
        )
        response = client.get(
            "/admin/submissions/sub-x/documents/doc-x",
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 307
    assert response.headers["location"] == "https://pub-abc123.r2.dev/uploads/xyz.pdf"


def test_admin_get_document_maps_not_found_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_document_location(
        engine: object, settings: object, submission_id: str, document_id: str
    ) -> SubmissionDocumentLocation:
        raise DocumentNotFoundError(document_id)

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.get_submission_document_location",
            fake_get_document_location,
        )
        response = client.get(
            "/admin/submissions/sub-x/documents/doc-missing",
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 404


def test_document_not_found_error_uses_custom_detail_when_given() -> None:
    # real fix (2026-07-31): the missing-physical-file case reuses this
    # same exception but with an accurate message, not the missing-row one
    default = DocumentNotFoundError("doc-x")
    assert "does not exist for this submission" in str(default)

    custom = DocumentNotFoundError("doc-x", detail="doc-x exists but its file is gone")
    assert str(custom) == "doc-x exists but its file is gone"
    assert custom.document_id == "doc-x"


# ── _parse_ranked_candidates: source/source_label (2026-08-02 real bug
# fix) -- a single response can mix all three matching tiers, so alumni_id
# alone can no longer tell an approved-corpus candidate from a fallback one ──


def test_parse_ranked_candidates_reads_explicit_source() -> None:
    response = {
        "ranked_candidates": [
            {
                "university_name": "Uni X",
                "meets_threshold": False,
                "rank": 1,
                "justification": "ok",
                "alumni_id": None,
                "source": "approved_corpus",
            }
        ]
    }
    result = _parse_ranked_candidates(response)
    assert result[0].source == "approved_corpus"
    assert (
        result[0].source_label == "Based on a similar student's counsellor-approved recommendation"
    )


def test_parse_ranked_candidates_defaults_missing_source_to_alumni_when_alumni_id_present() -> None:
    # real backward-compat case: response_json stored before `source`
    # existed has no such key at all -- alumni_id is still the correct
    # real signal for those old rows (approved-corpus didn't exist yet).
    response = {
        "ranked_candidates": [
            {
                "university_name": "Uni X",
                "meets_threshold": True,
                "rank": 1,
                "justification": "ok",
                "alumni_id": "alm-x",
            }
        ]
    }
    result = _parse_ranked_candidates(response)
    assert result[0].source == "alumni"
    assert result[0].source_label == "Based on a similar student's outcome"


def test_parse_ranked_candidates_defaults_missing_source_to_fallback_when_no_alumni_id() -> None:
    response = {
        "ranked_candidates": [
            {
                "university_name": "Uni X",
                "meets_threshold": False,
                "rank": 1,
                "justification": "ok",
                "alumni_id": None,
            }
        ]
    }
    result = _parse_ranked_candidates(response)
    assert result[0].source == "fallback"
    assert (
        result[0].source_label == "Based on matching the student's profile against university data"
    )


# ── admin records list + per-recommendation approve/flag (Phase 2 of the
# admin record-visibility plan, renamed from /leads 2026-08-01) ──────


@pytest.mark.enforce_admin_auth
def test_admin_records_route_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system.
    with TestClient(app) as client:
        response = client.get("/admin/records")
    assert response.status_code == 401


def test_admin_list_records_returns_real_data_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    record = RecordListItem(
        ai_response_id=1,
        submission_id="sub-x",
        name="Jane Doe",
        email="jane@example.com",
        previous_major="Computer Science",
        desired_degree_level="masters",
        desired_course=None,
        created_at="2026-07-31T12:00:00",  # type: ignore[arg-type]
        review_status=None,
        review_status_label="Unreviewed",
        path="university_fallback",
        path_label="Based on matching the student's profile against university data",
        opening_message="Hi Jane, ...",
        closing_advice="Good luck!",
        improvement_advice=None,
        data_quality_note=None,
        ranked_candidates=[],
    )

    async def fake_list_records(engine: object) -> list[RecordListItem]:
        return [record]

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr("app.services.student_submission_admin.list_records", fake_list_records)
        response = client.get("/admin/records", headers={"X-Shared-Secret": "top-secret"})
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["ai_response_id"] == 1
    assert body[0]["review_status"] is None
    assert body[0]["review_status_label"] == "Unreviewed"
    assert body[0]["path"] == "university_fallback"
    assert (
        body[0]["path_label"] == "Based on matching the student's profile against university data"
    )


# ── admin leads list (Feature 2, 2026-08-01) -- one row per student ──


@pytest.mark.enforce_admin_auth
def test_admin_leads_route_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system.
    with TestClient(app) as client:
        response = client.get("/admin/leads")
    assert response.status_code == 401


def test_admin_list_leads_returns_real_data_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    lead_with_suggestion = LeadListItem(
        submission_id="sub-x",
        name="Jane Doe",
        email="jane@example.com",
        phone="+1 234 567 8900",
        review_status=None,
        review_status_label="Unreviewed",
        priority="high",
        priority_label="High",
        created_at="2026-08-01T12:00:00",  # type: ignore[arg-type]
        suggested_universities=["Greenwich", "Brunel"],
        document_count=3,
    )
    lead_with_no_suggestion = LeadListItem(
        submission_id="sub-y",
        name="John Roe",
        email="john@example.com",
        phone="+1 234 567 8901",
        review_status=None,
        review_status_label="Unreviewed",
        priority=None,
        priority_label="Low",
        created_at="2026-08-01T12:05:00",  # type: ignore[arg-type]
        suggested_universities=[],
        document_count=0,
    )

    async def fake_list_leads(engine: object) -> list[LeadListItem]:
        return [lead_with_suggestion, lead_with_no_suggestion]

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr("app.services.student_submission_admin.list_leads", fake_list_leads)
        response = client.get("/admin/leads", headers={"X-Shared-Secret": "top-secret"})
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    assert body[0]["priority"] == "high"
    assert body[0]["priority_label"] == "High"
    assert body[0]["suggested_universities"] == ["Greenwich", "Brunel"]
    assert body[0]["document_count"] == 3
    assert body[1]["priority"] is None
    assert body[1]["priority_label"] == "Low"
    assert body[1]["suggested_universities"] == []
    assert body[1]["document_count"] == 0


@pytest.mark.enforce_admin_auth
def test_admin_review_candidate_route_returns_401_without_login() -> None:
    # 2026-08-03: moved off the shared secret entirely, onto the real
    # per-user RBAC system.
    with TestClient(app) as client:
        response = client.patch(
            "/admin/ai-responses/1/candidates/uni-x/review", json={"review_status": "approved"}
        )
    assert response.status_code == 401


# ── admin records, server-side paged list (GET /admin/records/page) ──


@pytest.mark.enforce_admin_auth
def test_admin_list_records_page_route_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/records/page")
    assert response.status_code == 401


def test_admin_list_records_page_passes_filters_and_returns_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_list_records_page(engine: object, **kwargs: Any) -> RecordListPage:
        captured.update(kwargs)
        return RecordListPage(
            items=[],
            page=1,
            page_size=10,
            total=0,
            total_pages=1,
            tab_counts=RecordTabCounts(all=59, unreviewed=168, approved=18, flagged=3),
        )

    monkeypatch.setattr(
        "app.services.student_submission_admin.list_records_page", fake_list_records_page
    )
    with TestClient(app) as client:
        response = client.get(
            "/admin/records/page", params={"tab": "flagged", "search": "  jane  ", "page": 3}
        )
    assert response.status_code == 200
    assert captured == {"page": 3, "page_size": 20, "tab": "flagged", "search": "jane"}
    assert response.json()["tab_counts"] == {
        "all": 59,
        "unreviewed": 168,
        "approved": 18,
        "flagged": 3,
    }


@pytest.mark.parametrize(
    "params",
    [{"page": 0}, {"page_size": 0}, {"page_size": 101}, {"tab": "nope"}, {"search": "x" * 101}],
)
def test_admin_list_records_page_rejects_bad_params(params: dict[str, Any]) -> None:
    with TestClient(app) as client:
        response = client.get("/admin/records/page", params=params)
    assert response.status_code == 422


# ── admin leads, server-side paged list (GET /admin/leads/page) ──


@pytest.mark.enforce_admin_auth
def test_admin_list_leads_page_route_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/leads/page")
    assert response.status_code == 401


def test_admin_list_leads_page_passes_filters_and_returns_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_list_leads_page(engine: object, **kwargs: Any) -> LeadListPage:
        captured.update(kwargs)
        return LeadListPage(
            items=[
                LeadListItem(
                    submission_id="sub-x",
                    name="Jane Doe",
                    email="jane@example.com",
                    phone="+1 234 567 8900",
                    review_status=None,
                    review_status_label="Unreviewed",
                    priority="high",
                    priority_label="High",
                    created_at="2026-08-01T12:00:00",  # type: ignore[arg-type]
                    suggested_universities=["Greenwich"],
                    document_count=1,
                )
            ],
            page=2,
            page_size=20,
            total=21,
            total_pages=2,
            tab_counts=LeadTabCounts(all=21, unreviewed=15, approved=4, flagged=2),
            stats=LeadStats(total=40, unreviewed=30, high_priority=9, flagged=4, approved=6),
        )

    monkeypatch.setattr(
        "app.services.student_submission_admin.list_leads_page", fake_list_leads_page
    )
    with TestClient(app) as client:
        response = client.get(
            "/admin/leads/page",
            params={
                "page": 2,
                "tab": "unreviewed",
                "priority": "high",
                "sort": "priority",
                "date_from": "2026-08-01",
                "date_to": "2026-08-31",
                "search": "  jane  ",
            },
        )
    assert response.status_code == 200
    assert captured == {
        "page": 2,
        "page_size": 20,  # default: 20 per page
        "tab": "unreviewed",
        "priority": "high",
        "sort": "priority",
        "date_from": "2026-08-01",
        "date_to": "2026-08-31",
        "search": "jane",  # trimmed
    }
    body = response.json()
    assert body["total"] == 21 and body["total_pages"] == 2 and body["page"] == 2
    assert body["tab_counts"] == {"all": 21, "unreviewed": 15, "approved": 4, "flagged": 2}
    assert body["stats"]["high_priority"] == 9
    assert body["items"][0]["suggested_universities"] == ["Greenwich"]


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
        {"tab": "not-a-real-tab"},
        {"priority": "medium"},
        {"sort": "name"},
        {"date_from": "08/01/2026"},
        {"date_to": "not-a-date"},
        {"search": "x" * 101},
    ],
)
def test_admin_list_leads_page_rejects_bad_params(params: dict[str, Any]) -> None:
    with TestClient(app) as client:
        response = client.get("/admin/leads/page", params=params)
    assert response.status_code == 422


# ── admin leads CSV export (full detail, server-side) ──


@pytest.mark.enforce_admin_auth
def test_admin_export_leads_route_returns_401_without_login() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/leads/export")
    assert response.status_code == 401


def test_admin_export_leads_returns_real_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_export_leads_csv(engine: object, settings: object, **kwargs: Any) -> str:
        captured.update(kwargs)
        return "Name,Email\r\nJane Doe,jane@example.com\r\n"

    monkeypatch.setattr(
        "app.services.student_submission_admin.export_leads_csv", fake_export_leads_csv
    )
    with TestClient(app) as client:
        response = client.get(
            "/admin/leads/export",
            params={"tab": "unreviewed", "priority": "high", "search": "jane"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert "leads_export_" in response.headers["content-disposition"]
    assert response.text == "Name,Email\r\nJane Doe,jane@example.com\r\n"
    assert captured == {
        "tab": "unreviewed",
        "priority": "high",
        "date_from": None,
        "date_to": None,
        "search": "jane",
    }


def test_admin_export_leads_filename_reflects_date_range(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_export_leads_csv(engine: object, settings: object, **kwargs: Any) -> str:
        return "Name,Email\r\n"

    monkeypatch.setattr(
        "app.services.student_submission_admin.export_leads_csv", fake_export_leads_csv
    )
    with TestClient(app) as client:
        response = client.get(
            "/admin/leads/export",
            params={"date_from": "2026-08-01", "date_to": "2026-08-14"},
        )

    assert response.status_code == 200
    assert 'filename="leads_export_2026-08-01_to_2026-08-14.csv"' in (
        response.headers["content-disposition"]
    )


def test_admin_export_leads_rejects_invalid_tab() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/leads/export", params={"tab": "not-a-real-tab"})
    assert response.status_code == 422


def test_admin_export_leads_rejects_invalid_priority() -> None:
    with TestClient(app) as client:
        response = client.get("/admin/leads/export", params={"priority": "medium"})
    assert response.status_code == 422


def test_admin_review_candidate_approves_with_correct_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_set_review_status(
        engine: object, ai_response_id: int, master_university_id: str, review_status: str
    ) -> CandidateReviewResponse:
        assert ai_response_id == 1
        assert master_university_id == "uni-x"
        assert review_status == "approved"
        return CandidateReviewResponse(
            ai_response_id=1,
            master_university_id="uni-x",
            review_status="approved",
            review_status_label="Approved",
        )

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.set_candidate_review_status",
            fake_set_review_status,
        )
        response = client.patch(
            "/admin/ai-responses/1/candidates/uni-x/review",
            json={"review_status": "approved"},
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 200
    assert response.json() == {
        "ai_response_id": 1,
        "master_university_id": "uni-x",
        "review_status": "approved",
        "review_status_label": "Approved",
    }


def test_admin_review_candidate_flushes_the_search_cache_after_the_corpus_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    async def fake_set_review_status(
        engine: object, ai_response_id: int, master_university_id: str, review_status: str
    ) -> CandidateReviewResponse:
        return CandidateReviewResponse(
            ai_response_id=1,
            master_university_id="uni-x",
            review_status=review_status,  # type: ignore[arg-type]
            review_status_label=review_status.title(),
        )

    async def fake_sync(*args: object, **kwargs: object) -> None:
        order.append("sync")

    async def fake_orphan(*args: object, **kwargs: object) -> None:
        order.append("orphan")

    async def fake_flush(redis: object) -> None:
        order.append("flush")

    monkeypatch.setattr(
        "app.services.student_submission_admin.set_candidate_review_status", fake_set_review_status
    )
    monkeypatch.setattr(
        "app.api.routes.student_submissions.sync_approved_recommendation", fake_sync
    )
    monkeypatch.setattr(
        "app.api.routes.student_submissions.orphan_approved_recommendations_for_ai_response",
        fake_orphan,
    )
    monkeypatch.setattr(
        "app.api.routes.student_submissions.search_cache.invalidate_all", fake_flush
    )

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        for status_value in ("approved", "flagged"):
            client.patch(
                "/admin/ai-responses/1/candidates/uni-x/review",
                json={"review_status": status_value},
                headers={"X-Shared-Secret": "top-secret"},
            )

    # the flush comes AFTER the write it is reacting to, in both directions
    assert order == ["sync", "flush", "orphan", "flush"]


def test_admin_review_candidate_rejects_an_invalid_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        response = client.patch(
            "/admin/ai-responses/1/candidates/uni-x/review",
            json={"review_status": "not-a-real-status"},
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 422


def test_admin_review_candidate_maps_ai_response_not_found_to_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_set_review_status(
        engine: object, ai_response_id: int, master_university_id: str, review_status: str
    ) -> CandidateReviewResponse:
        raise AiResponseNotFoundError(ai_response_id)

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.set_candidate_review_status",
            fake_set_review_status,
        )
        response = client.patch(
            "/admin/ai-responses/999/candidates/uni-x/review",
            json={"review_status": "flagged"},
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 404


def test_admin_review_candidate_maps_candidate_not_found_to_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_set_review_status(
        engine: object, ai_response_id: int, master_university_id: str, review_status: str
    ) -> CandidateReviewResponse:
        raise CandidateNotFoundError(ai_response_id, master_university_id)

    with TestClient(app) as client:
        monkeypatch.setattr(client.app.state.settings, "crm_shared_secret", "top-secret")
        monkeypatch.setattr(
            "app.services.student_submission_admin.set_candidate_review_status",
            fake_set_review_status,
        )
        response = client.patch(
            "/admin/ai-responses/1/candidates/uni-not-a-candidate/review",
            json={"review_status": "flagged"},
            headers={"X-Shared-Secret": "top-secret"},
        )
    assert response.status_code == 404


# ── DELETE /admin/leads/{submission_id}: hard-delete a lead, gated by the
# separate, narrower leads:delete permission ──


def test_admin_delete_lead_route_returns_report(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.admin_actions import DeleteStudentSubmissionReport

    async def fake_delete(engine: object, settings: object, submission_id: str) -> Any:
        return DeleteStudentSubmissionReport(
            submission_id=submission_id, approved_corpus_vectors_deleted=1, success=True
        )

    monkeypatch.setattr("app.services.admin_actions.delete_student_submission", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/admin/leads/sub-xyz")

    assert response.status_code == 200
    body = response.json()
    assert body["submission_id"] == "sub-xyz"
    assert body["approved_corpus_vectors_deleted"] == 1
    assert body["success"] is True


def test_admin_delete_lead_route_unknown_id_returns_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_delete(engine: object, settings: object, submission_id: str) -> Any:
        raise SubmissionNotFoundError(submission_id)

    monkeypatch.setattr("app.services.admin_actions.delete_student_submission", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/admin/leads/sub-missing")

    assert response.status_code == 404


def test_admin_delete_lead_route_pinecone_failure_returns_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.admin_actions import PineconeDeleteError

    async def fake_delete(engine: object, settings: object, submission_id: str) -> Any:
        raise PineconeDeleteError("vector still present after every retry")

    monkeypatch.setattr("app.services.admin_actions.delete_student_submission", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/admin/leads/sub-xyz")

    assert response.status_code == 502


def test_admin_delete_lead_route_not_configured_returns_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.admin_actions import AdminActionNotConfiguredError

    async def fake_delete(engine: object, settings: object, submission_id: str) -> Any:
        raise AdminActionNotConfiguredError("PINECONE_API_KEY")

    monkeypatch.setattr("app.services.admin_actions.delete_student_submission", fake_delete)

    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.delete("/admin/leads/sub-xyz")

    assert response.status_code == 503


# ── /widget/submit-documents: public, no secret gate, but exercises
# multipart + JSON-metadata parsing ──────────────────────────


def test_submit_documents_route_is_not_behind_the_secret_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_submit_documents(
        engine: object,
        settings: object,
        redis: object,
        files: list[tuple[str, bytes]],
        metadata: object,
    ) -> SubmitDocumentsResponse:
        captured["files"] = files
        captured["metadata"] = metadata
        return SubmitDocumentsResponse(
            submission_id="sub-x",
            classification=WidgetSubmissionResponse(status="classified", assigned_categories=["A"]),
            extracted_fields=ExtractedFieldsResponse(),
        )

    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", fake_submit_documents)
    with TestClient(app) as client:
        # deliberately NOT configuring/sending a shared secret -- must still work
        response = client.post(
            "/widget/submit-documents",
            files=[("files", ("transcript.txt", b"some text", "text/plain"))],
            data={"metadata": _metadata().model_dump_json()},
        )
    assert response.status_code == 200
    assert response.json()["submission_id"] == "sub-x"
    assert captured["files"] == [("transcript.txt", b"some text")]
    assert captured["metadata"].name == "Jane Doe"


def test_submit_documents_route_rejects_invalid_metadata_json() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-documents",
            files=[("files", ("transcript.txt", b"some text", "text/plain"))],
            data={"metadata": "{not valid json"},
        )
    assert response.status_code == 422


def test_submit_documents_route_maps_no_documents_error_to_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_submit_documents(*args: object, **kwargs: object) -> SubmitDocumentsResponse:
        raise NoDocumentsError()

    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", fake_submit_documents)
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-documents",
            files=[("files", ("transcript.txt", b"some text", "text/plain"))],
            data={"metadata": _metadata().model_dump_json()},
        )
    assert response.status_code == 422


# ── PATCH /widget/submissions/{id}/review: also public, no secret gate --
# the review screen's finalize step ──────────────────────────


def _review_payload(**overrides: object) -> dict[str, object]:
    return {
        "previous_major": "Computer Science",
        "previous_degree_level": "BSc",
        "cgpa": 3.7,
        "cgpa_scale": 4.0,
        "desired_degree_level": "masters",
        "priority": "low",
        **overrides,
    }


def test_review_route_is_not_behind_the_secret_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review_submission(
        engine: object, submission_id: str, review: ReviewSubmissionRequest
    ) -> WidgetSubmissionResponse:
        return WidgetSubmissionResponse(status="classified", assigned_categories=["A"])

    monkeypatch.setattr("app.api.routes.widget.review_submission_service", fake_review_submission)
    with TestClient(app) as client:
        # deliberately NOT configuring/sending a shared secret -- must still work
        response = client.patch("/widget/submissions/sub-x/review", json=_review_payload())
    assert response.status_code == 200
    assert response.json()["status"] == "classified"


def test_review_route_maps_submission_not_found_to_404(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_review_submission(
        engine: object, submission_id: str, review: ReviewSubmissionRequest
    ) -> WidgetSubmissionResponse:
        raise SubmissionNotFoundError(submission_id)

    monkeypatch.setattr("app.api.routes.widget.review_submission_service", fake_review_submission)
    with TestClient(app) as client:
        response = client.patch("/widget/submissions/sub-x/review", json=_review_payload())
    assert response.status_code == 404


def test_review_route_rejects_invalid_body() -> None:
    with TestClient(app) as client:
        response = client.patch(
            "/widget/submissions/sub-x/review",
            json=_review_payload(cgpa_scale=20.0),
        )
    assert response.status_code == 422


def test_review_route_accepts_a_payload_with_no_cgpa_but_a_grade_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def fake_review_submission(
        engine: object, submission_id: str, review: ReviewSubmissionRequest
    ) -> WidgetSubmissionResponse:
        captured["review"] = review
        return WidgetSubmissionResponse(status="classified", assigned_categories=["A"])

    monkeypatch.setattr("app.api.routes.widget.review_submission_service", fake_review_submission)
    payload = {k: v for k, v in _review_payload().items() if k != "cgpa"} | {
        "grade_descriptor": "First Class Honours"
    }
    with TestClient(app) as client:
        response = client.patch("/widget/submissions/sub-x/review", json=payload)

    assert response.status_code == 200
    review = captured["review"]
    assert review.cgpa is None
    assert review.grade_descriptor == "First Class Honours"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([("files", (f"{n}.pdf", b"%PDF-", "application/pdf")) for n in range(21)], "at most 20"),
        ([("files", ("big.pdf", b"0" * (26 * 1024 * 1024), "application/pdf"))], "in total"),
    ],
)
def test_submit_documents_refuses_too_much_before_processing(
    monkeypatch: pytest.MonkeyPatch, files: list[Any], expected: str
) -> None:
    async def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("the pipeline must not start")

    monkeypatch.setattr("app.api.routes.widget.submit_documents_service", never)
    with TestClient(app) as client:
        response = client.post(
            "/widget/submit-documents",
            files=files,
            data={"metadata": _metadata().model_dump_json()},
        )
    assert response.status_code == 413
    assert expected in response.json()["detail"]


@pytest.mark.parametrize("path", ["/alumni/stored", "/universities/u-1/scrape-runs"])
def test_list_endpoints_refuse_an_unbounded_limit(path: str) -> None:
    with TestClient(app, headers=ADMIN_AUTH_HEADERS) as client:
        response = client.get(f"{path}?limit=100000")
    assert response.status_code == 422
