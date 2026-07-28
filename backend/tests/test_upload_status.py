"""Unit tests for the ephemeral alumni upload-in-progress tracking (fake redis)."""

import asyncio
from typing import Any

from app.services import upload_status


class FakeRedis:
    """Just enough of redis.asyncio for upload_status: set-ex, get."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.last_ttl: int | None = None

    async def set(self, key: str, value: str, ex: int | None = None) -> Any:
        self.store[key] = value
        self.last_ttl = ex
        return True

    async def get(self, key: str) -> Any:
        return self.store.get(key)


def test_set_processing_then_get_status() -> None:
    redis = FakeRedis()

    asyncio.run(upload_status.set_processing(redis, "attempt-1"))

    assert asyncio.run(upload_status.get_status(redis, "attempt-1")) == {"status": "processing"}
    assert redis.last_ttl == upload_status.UPLOAD_STATUS_TTL_SECONDS


def test_set_done_then_get_status_carries_batch_id() -> None:
    redis = FakeRedis()

    asyncio.run(upload_status.set_done(redis, "attempt-1", "bat-abc123"))

    assert asyncio.run(upload_status.get_status(redis, "attempt-1")) == {
        "status": "done",
        "batch_id": "bat-abc123",
    }


def test_set_failed_then_get_status_carries_error() -> None:
    redis = FakeRedis()

    asyncio.run(upload_status.set_failed(redis, "attempt-1", "rate limited"))

    assert asyncio.run(upload_status.get_status(redis, "attempt-1")) == {
        "status": "failed",
        "error": "rate limited",
    }


def test_get_status_returns_none_when_missing_or_expired() -> None:
    redis = FakeRedis()

    assert asyncio.run(upload_status.get_status(redis, "attempt-never-existed")) is None


def test_get_status_accepts_bytes_values() -> None:
    # the real client returns bytes when decode_responses is off
    redis = FakeRedis()
    redis.store["alumni_upload:attempt-1"] = b'{"status": "processing"}'

    assert asyncio.run(upload_status.get_status(redis, "attempt-1")) == {"status": "processing"}


def test_attempt_ids_are_independent_keys() -> None:
    redis = FakeRedis()

    asyncio.run(upload_status.set_processing(redis, "attempt-1"))
    asyncio.run(upload_status.set_done(redis, "attempt-2", "bat-xyz"))

    assert asyncio.run(upload_status.get_status(redis, "attempt-1")) == {"status": "processing"}
    assert asyncio.run(upload_status.get_status(redis, "attempt-2")) == {
        "status": "done",
        "batch_id": "bat-xyz",
    }


def test_later_write_overwrites_earlier_status_for_same_attempt_id() -> None:
    # models add_documents' accepted limitation: attempt_id = batch_id means
    # two concurrent calls against the same batch share one key
    redis = FakeRedis()

    asyncio.run(upload_status.set_processing(redis, "bat-abc123"))
    asyncio.run(upload_status.set_done(redis, "bat-abc123", "bat-abc123"))

    assert asyncio.run(upload_status.get_status(redis, "bat-abc123")) == {
        "status": "done",
        "batch_id": "bat-abc123",
    }
