"""Shared low-level helper for Pinecone vector deletion: fetch-back
confirmation and the poll-with-backoff wait schedule used before declaring a
delete confirmed. Used by admin_actions.py's Delete Entity, Purge, and
Delete Alumni Profile actions, all of which delete Pinecone vectors first
and only touch Postgres once the delete is confirmed gone.

PINECONE_FETCH_BATCH_SIZE and PINECONE_CONFIRM_WAITS_SECONDS are also the
canonical source for pinecone_status_sync.py's write-confirmation helper --
the two polled the same fetch-back batch size and backoff schedule under
separate names before this consolidation.
"""

from typing import Any

PINECONE_DELETE_BATCH_SIZE = 1000  # Pinecone's per-request id limit
PINECONE_FETCH_BATCH_SIZE = 100  # fetch-back confirmation batch (shared with pinecone_status_sync)
# serverless deletes/writes are eventually consistent: poll the fetch-back with
# these waits before declaring a vector undeleted/unconfirmed (~15s total patience)
PINECONE_CONFIRM_WAITS_SECONDS = (1.0, 2.0, 4.0, 8.0)


class PineconeDeleteError(Exception):
    """The Pinecone delete could not be confirmed — vectors may still exist.

    Raised BEFORE any Postgres row is touched, so aborting is always safe.
    """


def _still_present(index: Any, vector_ids: list[str]) -> list[str]:
    survivors: list[str] = []
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        survivors.extend(vector_id for vector_id in batch if vector_id in fetched)
    return survivors
