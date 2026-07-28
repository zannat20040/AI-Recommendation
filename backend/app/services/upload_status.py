"""Ephemeral "is this upload still running" tracking for the alumni
bulk-upload / add-documents pipeline (app/services/alumni.py), in Redis --
same pattern as scrape_lock.py's per-university run locks.

This is visibility only, not coordination: unlike scrape_lock, nothing here
ever blocks a second call or dedups against a prior one. A retried upload
still fully re-executes and can still create a duplicate batch -- that risk
is a deliberately deferred backlog item, not something this module fixes.

`attempt_id` is a caller-chosen lookup token, decoupled from batch_id (never
used as a primary key or for dedup):
- add_documents uses attempt_id = batch_id, since the batch already exists
  before the slow work starts.
- bulk_upload has no batch_id until the (possibly interrupted) response
  comes back, so its caller generates a random attempt_id up front purely
  so the frontend has something to poll if the connection drops.

Known limitation: because add_documents keys on batch_id, two concurrent
add_documents calls against the SAME batch share one Redis key -- the
second call's set_processing overwrites the first's status, and whichever
call's set_done/set_failed lands last wins. Harmless for the common case
(one admin, one batch, one call at a time); not fixed here since a fix
needs a per-call sub-key, which adds complexity this minimal pass skips.
"""

import json

from redis.asyncio import Redis

# Not derived from a formal worst-case model -- a round, generous guess,
# checked after the fact against one real data point: the stored Shabnoor
# batch's 13-document original bulk_upload (dev DB, bat-a4602ee7d5c8) has
# document created_at timestamps spanning 2026-07-18T14:58:09.72 to
# 14:58:26.39 -- ~16.7s of real per-file OCR/redaction/LLM time for 13
# files, i.e. roughly 60x headroom under this TTL even before adding the
# one batch-wide merge call. Scanned-PDF OCR or heavier rate-limiting could
# push a real run well past this single sample, so this is a sanity check
# on the guess, not proof it covers every case.
#
# Also the safety net for a crashed/killed backend (this project's dev
# workflow kills and restarts uvicorn after backend changes): the key
# self-expires instead of a "processing" flag lying forever with no
# finally-block ever running to clear it.
UPLOAD_STATUS_TTL_SECONDS = 20 * 60


def _key(attempt_id: str) -> str:
    return f"alumni_upload:{attempt_id}"


async def set_processing(redis: Redis, attempt_id: str) -> None:
    await redis.set(
        _key(attempt_id), json.dumps({"status": "processing"}), ex=UPLOAD_STATUS_TTL_SECONDS
    )


async def set_done(redis: Redis, attempt_id: str, batch_id: str) -> None:
    await redis.set(
        _key(attempt_id),
        json.dumps({"status": "done", "batch_id": batch_id}),
        ex=UPLOAD_STATUS_TTL_SECONDS,
    )


async def set_failed(redis: Redis, attempt_id: str, error: str) -> None:
    await redis.set(
        _key(attempt_id),
        json.dumps({"status": "failed", "error": error}),
        ex=UPLOAD_STATUS_TTL_SECONDS,
    )


async def get_status(redis: Redis, attempt_id: str) -> dict | None:
    """None means "unknown" to the caller -- the key expired or never
    existed (e.g. the server restarted mid-request, so no finally block
    ever wrote a terminal state). Never conflated with "failed": unknown is
    genuinely indeterminate, not a known-bad outcome."""
    value = await redis.get(_key(attempt_id))
    if value is None:
        return None
    return json.loads(value)
