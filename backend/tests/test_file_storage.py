"""app/services/file_storage.py -- the FileStorage Protocol + R2 backend
for POST /files/upload. Same fake-SDK-object recording technique
test_scraping.py's _patch_fake_pinecone already uses for Pinecone (monkeypatch
the SDK's own client constructor, not an httpx layer -- minio is sync and has
no httpx.AsyncClient to intercept the way test_email.py's _patch_httpx does)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import file_storage


class _FakeMinioClient:
    def __init__(self) -> None:
        self.put_object_calls: list[dict[str, Any]] = []

    def put_object(
        self,
        bucket_name: str,
        object_name: str,
        data: Any,
        length: int,
        content_type: str = "application/octet-stream",
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        self.put_object_calls.append(
            {
                "bucket_name": bucket_name,
                "object_name": object_name,
                "body": data.read(),
                "length": length,
                "content_type": content_type,
                "metadata": metadata,
            }
        )
        return None


def _patch_minio(monkeypatch: pytest.MonkeyPatch) -> _FakeMinioClient:
    fake_client = _FakeMinioClient()
    monkeypatch.setattr("app.services.file_storage.Minio", lambda *args, **kwargs: fake_client)
    return fake_client


def _r2_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[file_storage.R2FileStorage, _FakeMinioClient]:
    fake_client = _patch_minio(monkeypatch)
    storage = file_storage.R2FileStorage(
        account_id="acct-x",
        access_key_id="key-x",
        secret_access_key="secret-x",
        bucket_name="my-bucket",
        public_base_url="https://pub-abc123.r2.dev/",  # trailing slash -- must not double up
    )
    return storage, fake_client


def test_r2_upload_calls_put_object_with_the_real_bucket_and_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, fake_client = _r2_storage(monkeypatch)

    url = asyncio.run(storage.upload(b"hello world", "uploads/abc.txt", "text/plain"))

    assert len(fake_client.put_object_calls) == 1
    call = fake_client.put_object_calls[0]
    assert call["bucket_name"] == "my-bucket"
    assert call["object_name"] == "uploads/abc.txt"
    assert call["body"] == b"hello world"
    assert call["length"] == len(b"hello world")
    assert call["content_type"] == "text/plain"
    assert url == "https://pub-abc123.r2.dev/uploads/abc.txt"


def test_r2_public_base_url_trailing_slash_is_stripped_not_doubled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, _ = _r2_storage(monkeypatch)

    url = asyncio.run(storage.upload(b"x", "uploads/y.png", "image/png"))

    assert "//uploads" not in url.removeprefix("https:")


def test_get_file_storage_raises_when_r2_is_not_configured() -> None:
    from app.core.config import Settings

    settings = Settings(
        r2_account_id="",
        r2_access_key_id="",
        r2_secret_access_key="",
        r2_bucket_name="",
        r2_public_base_url="",
    )

    with pytest.raises(file_storage.FileStorageNotConfiguredError):
        file_storage.get_file_storage(settings)


def test_get_file_storage_raises_when_only_partially_configured() -> None:
    from app.core.config import Settings

    settings = Settings(
        r2_account_id="acct-x",
        r2_access_key_id="key-x",
        r2_secret_access_key="",
        r2_bucket_name="my-bucket",
        r2_public_base_url="https://pub-abc.r2.dev",
    )

    with pytest.raises(file_storage.FileStorageNotConfiguredError):
        file_storage.get_file_storage(settings)


def test_upload_file_generates_a_random_key_preserving_the_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, fake_client = _r2_storage(monkeypatch)

    key, url, size_bytes = asyncio.run(
        file_storage.upload_file(storage, b"pdf bytes here", "report.pdf", "application/pdf")
    )

    assert key.startswith("uploads/")
    assert key.endswith(".pdf")
    assert url.endswith(key)
    assert size_bytes == len(b"pdf bytes here")


def test_upload_file_rejects_a_file_over_the_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    storage, fake_client = _r2_storage(monkeypatch)
    oversized = b"x" * (file_storage.MAX_UPLOAD_BYTES + 1)

    with pytest.raises(file_storage.FileTooLargeError):
        asyncio.run(
            file_storage.upload_file(storage, oversized, "big.bin", "application/octet-stream")
        )

    assert fake_client.put_object_calls == []  # rejected before ever reaching the network


def test_upload_file_passes_content_disposition_through_to_put_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage, fake_client = _r2_storage(monkeypatch)

    asyncio.run(
        file_storage.upload_file(
            storage,
            b"pdf bytes",
            "transcript.pdf",
            "application/pdf",
            content_disposition='attachment; filename="transcript.pdf"',
        )
    )

    assert fake_client.put_object_calls[0]["metadata"] == {
        "content-disposition": 'attachment; filename="transcript.pdf"'
    }


def test_upload_omits_content_disposition_when_not_given(monkeypatch: pytest.MonkeyPatch) -> None:
    storage, fake_client = _r2_storage(monkeypatch)

    asyncio.run(file_storage.upload_file(storage, b"x", "x.txt", "text/plain"))

    assert fake_client.put_object_calls[0]["metadata"] is None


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
