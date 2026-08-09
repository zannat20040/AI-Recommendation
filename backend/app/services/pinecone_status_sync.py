"""Shared low-level helper for writing Pinecone vector status metadata and
confirming it landed: update, then fetch back and verify with bounded
backoff. Used by cutover.py's flip, its crash-recovery consistency heal, and
(via cutover.apply_vector_statuses_sync, the public seam) other admin
actions that flip vector status outside a cutover, e.g. Remove Link's flag
cascade.

PINECONE_FETCH_BATCH_SIZE and PINECONE_CONFIRM_WAITS_SECONDS are imported
from pinecone_delete.py rather than redefined here -- both this write
confirmation and admin_actions.py's delete confirmation polled the identical
batch size and backoff schedule under separate names before this
consolidation.
"""

import time
from typing import Any

from pinecone import Pinecone

from app.core.config import Settings
from app.services.pinecone_delete import PINECONE_CONFIRM_WAITS_SECONDS, PINECONE_FETCH_BATCH_SIZE


class PineconeFlipError(Exception):
    """The Pinecone metadata flip failed or could not be confirmed."""


def _fetch_vector_statuses_sync(settings: Settings, chunk_ids: list[int]) -> dict[int, str | None]:
    """chunk_id -> status metadata of its Pinecone vector; None = vector is missing."""
    index = Pinecone(api_key=settings.pinecone_api_key).Index(settings.pinecone_university_index)
    statuses: dict[int, str | None] = {}
    vector_ids = [str(chunk_id) for chunk_id in chunk_ids]
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        for vector_id in batch:
            vector = fetched.get(vector_id)
            statuses[int(vector_id)] = (
                None if vector is None else (vector.metadata or {}).get("status")
            )
    return statuses


def _unconfirmed_statuses(
    index: Any, expected: dict[str, str]
) -> dict[str, tuple[str, str | None]]:
    """vector id -> (expected status, observed status or None if missing) for
    every vector whose fetched state does not yet reflect the write."""
    problems: dict[str, tuple[str, str | None]] = {}
    vector_ids = list(expected)
    for start in range(0, len(vector_ids), PINECONE_FETCH_BATCH_SIZE):
        batch = vector_ids[start : start + PINECONE_FETCH_BATCH_SIZE]
        fetched = index.fetch(ids=batch).vectors
        for vector_id in batch:
            vector = fetched.get(vector_id)
            observed = None if vector is None else (vector.metadata or {}).get("status")
            if vector is None or observed != expected[vector_id]:
                problems[vector_id] = (expected[vector_id], observed)
    return problems


def _set_pinecone_status_sync(settings: Settings, statuses: dict[int, str], confirm: bool) -> None:
    """Apply status metadata to vectors; with confirm, fetch back and verify each one.

    Pinecone serverless writes are eventually consistent — a fetch issued
    immediately after a write can return the pre-write state for a few
    seconds (observed live for deletes on 2026-07-16, same lag applies to
    metadata updates). Confirmation therefore polls with bounded backoff;
    only vectors that never converge fail the flip.
    """
    pinecone = Pinecone(api_key=settings.pinecone_api_key)
    index = pinecone.Index(settings.pinecone_university_index)
    for chunk_id, status in statuses.items():
        index.update(id=str(chunk_id), set_metadata={"status": status})
    if not confirm:
        return
    expected = {str(chunk_id): status for chunk_id, status in statuses.items()}
    for wait in (*PINECONE_CONFIRM_WAITS_SECONDS, None):
        problems = _unconfirmed_statuses(index, expected)
        if not problems:
            return
        if wait is None:
            details = "; ".join(
                (
                    f"vector {vector_id} is missing from Pinecone"
                    if observed is None
                    else (
                        f"vector {vector_id} status is {observed!r} after the flip, "
                        f"expected {wanted!r}"
                    )
                )
                for vector_id, (wanted, observed) in list(problems.items())[:5]
            )
            raise PineconeFlipError(
                f"{len(problems)} vectors unconfirmed after "
                f"{len(PINECONE_CONFIRM_WAITS_SECONDS)} confirmation retries: {details}"
            )
        time.sleep(wait)
        # only the laggards get re-checked on the next poll
        expected = {vector_id: wanted for vector_id, (wanted, _) in problems.items()}
