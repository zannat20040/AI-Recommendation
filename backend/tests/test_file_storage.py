"""app/services/file_storage.py -- the FileStorage Protocol, the real
CrmFileStorage backend for POST /files/upload, and resolve_r2_url (kept as
a pure, no-network read-side function for pre-2026-10-01 r2:// storage_path
rows -- R2 upload itself was removed 2026-10-24, see file_storage.py's own
docstring). _FakeFileStorage below is a minimal, local stand-in for the
FileStorage Protocol, used only to exercise upload_file's own policy logic
(key generation, size limit, content_disposition passthrough) without
depending on either real backend."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import file_storage


class _FakeFileStorage:
    def __init__(self) -> None:
        self.upload_calls: list[dict[str, Any]] = []

    async def upload(
        self, data: bytes, key: str, content_type: str, content_disposition: str | None = None
    ) -> str:
        self.upload_calls.append(
            {
                "data": data,
                "key": key,
                "content_type": content_type,
                "content_disposition": content_disposition,
            }
        )
        return f"https://fake.example/{key}"


def test_get_file_storage_raises_for_r2_the_removed_upload_provider() -> None:
    from app.core.config import Settings

    settings = Settings(file_storage_provider="r2", r2_public_base_url="https://pub-abc.r2.dev")

    with pytest.raises(file_storage.FileStorageNotConfiguredError, match="r2"):
        file_storage.get_file_storage(settings)


def test_get_file_storage_defaults_to_crm() -> None:
    from app.core.config import Settings

    settings = Settings(crm_api_email="", crm_api_password="")

    assert settings.file_storage_provider == "crm"
    with pytest.raises(file_storage.FileStorageNotConfiguredError):
        file_storage.get_file_storage(settings)  # no redis -- fails loudly, not silently


def test_get_file_storage_crm_raises_when_redis_is_missing() -> None:
    from app.core.config import Settings

    settings = Settings(file_storage_provider="crm", crm_api_email="a@b.com", crm_api_password="pw")

    with pytest.raises(file_storage.FileStorageNotConfiguredError, match="redis"):
        file_storage.get_file_storage(settings)


def test_get_file_storage_crm_raises_when_credentials_are_missing() -> None:
    from unittest.mock import MagicMock

    from app.core.config import Settings

    settings = Settings(file_storage_provider="crm", crm_api_email="", crm_api_password="")

    with pytest.raises(file_storage.FileStorageNotConfiguredError, match="CRM_API_EMAIL"):
        file_storage.get_file_storage(settings, MagicMock())


def test_get_file_storage_crm_returns_a_crm_file_storage_when_configured() -> None:
    from unittest.mock import MagicMock

    from app.core.config import Settings

    settings = Settings(file_storage_provider="crm", crm_api_email="a@b.com", crm_api_password="pw")

    storage = file_storage.get_file_storage(settings, MagicMock())

    assert isinstance(storage, file_storage.CrmFileStorage)


def test_upload_file_generates_a_random_key_preserving_the_extension() -> None:
    storage = _FakeFileStorage()

    key, url, size_bytes = asyncio.run(
        file_storage.upload_file(storage, b"pdf bytes here", "report.pdf", "application/pdf")
    )

    assert key.startswith("uploads/")
    assert key.endswith(".pdf")
    assert url.endswith(key)
    assert size_bytes == len(b"pdf bytes here")


def test_upload_file_rejects_a_file_over_the_size_limit() -> None:
    storage = _FakeFileStorage()
    oversized = b"x" * (file_storage.MAX_UPLOAD_BYTES + 1)

    with pytest.raises(file_storage.FileTooLargeError):
        asyncio.run(
            file_storage.upload_file(storage, oversized, "big.bin", "application/octet-stream")
        )

    assert storage.upload_calls == []  # rejected before ever reaching the backend


def test_upload_file_passes_content_disposition_through_to_the_backend() -> None:
    storage = _FakeFileStorage()

    asyncio.run(
        file_storage.upload_file(
            storage,
            b"pdf bytes",
            "transcript.pdf",
            "application/pdf",
            content_disposition='attachment; filename="transcript.pdf"',
        )
    )

    assert storage.upload_calls[0]["content_disposition"] == 'attachment; filename="transcript.pdf"'


def test_upload_omits_content_disposition_when_not_given() -> None:
    storage = _FakeFileStorage()

    asyncio.run(file_storage.upload_file(storage, b"x", "x.txt", "text/plain"))

    assert storage.upload_calls[0]["content_disposition"] is None


def test_resolve_r2_url_builds_the_real_url_from_the_key() -> None:
    from app.core.config import Settings

    settings = Settings(r2_public_base_url="https://pub-abc.r2.dev/")

    url = file_storage.resolve_r2_url(settings, "r2://uploads/xyz.pdf")

    assert url == "https://pub-abc.r2.dev/uploads/xyz.pdf"


def test_resolve_r2_url_rejects_a_non_r2_storage_path() -> None:
    from app.core.config import Settings

    settings = Settings(r2_public_base_url="https://pub-abc.r2.dev")

    with pytest.raises(ValueError):
        file_storage.resolve_r2_url(settings, "local://student-submissions/doc-x")


# ── CrmFileStorage ───────────────────────────────────────────────────


def test_crm_file_storage_upload_calls_crm_client_and_returns_its_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from app.core.config import Settings

    settings = Settings(crm_api_email="a@b.com", crm_api_password="pw")
    fake_redis = MagicMock()
    captured: dict[str, Any] = {}

    async def fake_upload_file(client, redis, settings_arg, filename, data, content_type):
        captured["redis"] = redis
        captured["settings"] = settings_arg
        captured["filename"] = filename
        captured["data"] = data
        captured["content_type"] = content_type
        return "https://cdn.example.com/shabujglobal-website/123_transcript.pdf"

    monkeypatch.setattr(
        "app.services.file_storage.crm_client.upload_file", AsyncMock(side_effect=fake_upload_file)
    )

    storage = file_storage.CrmFileStorage(settings, fake_redis)
    url = asyncio.run(storage.upload(b"pdf bytes", "uploads/abc123.pdf", "application/pdf"))

    assert url == "https://cdn.example.com/shabujglobal-website/123_transcript.pdf"
    assert captured["redis"] is fake_redis
    assert captured["settings"] is settings
    assert captured["filename"] == "abc123.pdf"  # basename of the key, not the full path
    assert captured["data"] == b"pdf bytes"
    assert captured["content_type"] == "application/pdf"


def test_crm_file_storage_upload_wraps_a_rejected_file_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from app.core.config import Settings
    from app.services import crm_client

    settings = Settings(crm_api_email="a@b.com", crm_api_password="pw")

    async def raising_upload_file(*args: object, **kwargs: object) -> str:
        raise crm_client.CrmUploadRejectedError("Only PDF, JPG, PNG, DOC, DOCX, XLS, and XLSX")

    monkeypatch.setattr(
        "app.services.file_storage.crm_client.upload_file",
        AsyncMock(side_effect=raising_upload_file),
    )

    storage = file_storage.CrmFileStorage(settings, MagicMock())

    with pytest.raises(file_storage.FileRejectedError):
        asyncio.run(storage.upload(b"x", "uploads/x.exe", "application/octet-stream"))


def test_resolve_crm_url_strips_the_scheme() -> None:
    url = file_storage.resolve_crm_url("crm://https://cdn.example.com/a/b.pdf")

    assert url == "https://cdn.example.com/a/b.pdf"


def test_resolve_crm_url_rejects_a_non_crm_storage_path() -> None:
    with pytest.raises(ValueError):
        file_storage.resolve_crm_url("r2://uploads/xyz.pdf")
