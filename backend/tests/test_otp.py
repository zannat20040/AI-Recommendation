"""app/services/otp.py -- the email-OTP unlock's real Redis-backed gate.

redact_for_lock is a pure function (no I/O) and tested unmarked, alongside
the rest of the default suite. Everything else here hits real Redis (real
code generation/hashing, real attempts/cooldown/resend-limit bookkeeping) --
marked smoke, same convention as this project's other real-infra tests.
"""

import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.config import get_settings
from app.services import otp
from app.services.matching import MatchResult
from app.services.matching_reasoning import RankedCandidate

pytestmark = pytest.mark.smoke


def _result() -> MatchResult:
    return MatchResult(
        path="university_fallback",
        opening_message="Opening",
        closing_advice="Closing advice",
        improvement_advice="Improvement advice",
        data_quality_note="Data quality note",
        ranked_candidates=[
            RankedCandidate(
                master_university_id="uni-a",
                university_name="Uni A",
                rank=1,
                justification="Justification A",
                apply_url="https://uni-a.example.com/apply",
            ),
            RankedCandidate(
                master_university_id="uni-b",
                university_name="Uni B",
                rank=2,
                justification="Justification B",
            ),
        ],
    )


async def _redis() -> Redis:
    return Redis.from_url(get_settings().redis_url)


async def _cleanup(redis: Redis, submission_id: str) -> None:
    await redis.delete(
        f"otp:{submission_id}:code",
        f"otp:{submission_id}:resend",
        f"otp:{submission_id}:resend_count",
        f"otp:{submission_id}:verified",
        f"otp:{submission_id}:result",
    )
    await redis.aclose()


async def _scenario_full_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    redis = await _redis()
    submission_id = f"sub-otp-smoke-{uuid4().hex[:8]}"
    fixed_code = "482913"
    monkeypatch.setattr(otp, "_generate_code", lambda: fixed_code)
    try:
        assert await otp.is_verified(redis, submission_id) is False

        # generate_and_send with no real SendGrid key configured (dev
        # default) -- degrades to logging, never raises.
        outcome = await otp.maybe_send_initial_code(
            redis, settings, submission_id, "student@example.com"
        )
        assert outcome == otp.SendOutcome.SENT

        # a second automatic call (e.g. a retried search) must be a no-op --
        # it must NOT rotate the code or reset the resend cooldown/count.
        outcome2 = await otp.maybe_send_initial_code(
            redis, settings, submission_id, "student@example.com"
        )
        assert outcome2 == otp.SendOutcome.SKIPPED_ALREADY_ACTIVE

        # wrong code: attempts increments, stays locked
        wrong = await otp.verify_code(redis, submission_id, "000000")
        assert wrong.outcome == otp.VerifyOutcome.WRONG
        assert wrong.attempts_remaining is None  # first miss -- budget withheld
        assert await otp.is_verified(redis, submission_id) is False

        # correct code: verifies, single-use (deleted after)
        ok = await otp.verify_code(redis, submission_id, fixed_code)
        assert ok.outcome == otp.VerifyOutcome.OK
        assert await otp.is_verified(redis, submission_id) is True

        # re-using the same (now-deleted) code must fail as EXPIRED, not WRONG
        reuse = await otp.verify_code(redis, submission_id, fixed_code)
        assert reuse.outcome == otp.VerifyOutcome.EXPIRED
    finally:
        await _cleanup(redis, submission_id)


def test_otp_full_cycle_generate_wrong_then_correct_then_single_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_scenario_full_cycle(monkeypatch))


async def _scenario_max_attempts() -> None:
    settings = get_settings()
    redis = await _redis()
    submission_id = f"sub-otp-smoke-{uuid4().hex[:8]}"
    try:
        await otp.maybe_send_initial_code(redis, settings, submission_id, "student@example.com")
        # 4 wrong attempts (attempts_remaining surfaced from the 2nd miss on)
        for i in range(4):
            result = await otp.verify_code(redis, submission_id, "999999")
            assert result.outcome == otp.VerifyOutcome.WRONG
            if i >= 1:
                assert result.attempts_remaining == otp.MAX_ATTEMPTS - (i + 1)
        # 5th wrong attempt crosses MAX_ATTEMPTS -- reported as EXPIRED, not
        # a distinct "locked out" state (approved design: never leak exactly
        # when the budget ran out)
        final = await otp.verify_code(redis, submission_id, "999999")
        assert final.outcome == otp.VerifyOutcome.EXPIRED
        # the code is gone outright now, even if the RIGHT code is tried next
        assert await redis.exists(otp._code_key(submission_id)) == 0
    finally:
        await _cleanup(redis, submission_id)


def test_otp_max_attempts_invalidates_code_and_reports_as_expired() -> None:
    asyncio.run(_scenario_max_attempts())


async def _scenario_resend_limits() -> None:
    settings = get_settings()
    redis = await _redis()
    submission_id = f"sub-otp-smoke-{uuid4().hex[:8]}"
    try:
        await otp.maybe_send_initial_code(redis, settings, submission_id, "student@example.com")
        # explicit resend, forced -- immediately hits the 60s cooldown
        # (the initial send above just set it)
        cooldown = await otp.resend_code(redis, settings, submission_id, "student@example.com")
        assert cooldown == otp.SendOutcome.COOLDOWN

        # clear the cooldown marker directly (this test isn't waiting 60
        # real seconds) to exercise the daily-limit path instead
        for _ in range(otp.MAX_RESENDS_PER_DAY - 1):  # 1 already sent above
            await redis.delete(otp._resend_marker_key(submission_id))
            outcome = await otp.resend_code(redis, settings, submission_id, "student@example.com")
            assert outcome == otp.SendOutcome.SENT

        await redis.delete(otp._resend_marker_key(submission_id))
        limited = await otp.resend_code(redis, settings, submission_id, "student@example.com")
        assert limited == otp.SendOutcome.RESEND_LIMIT_REACHED

        # email-change bypasses the cooldown but NOT the daily limit
        bypassed = await otp.resend_code_for_new_email(
            redis, settings, submission_id, "new@example.com"
        )
        assert bypassed == otp.SendOutcome.RESEND_LIMIT_REACHED
    finally:
        await _cleanup(redis, submission_id)


def test_otp_resend_cooldown_and_daily_limit() -> None:
    asyncio.run(_scenario_resend_limits())


async def _scenario_cache_roundtrip() -> None:
    redis = await _redis()
    submission_id = f"sub-otp-smoke-{uuid4().hex[:8]}"
    try:
        result = _result()
        await otp.cache_full_result(redis, submission_id, result)
        fetched = await otp.get_full_result(redis, submission_id)
        assert fetched is not None
        assert fetched.closing_advice == "Closing advice"
        assert len(fetched.ranked_candidates) == 2

        missing = await otp.get_full_result(redis, f"{submission_id}-nonexistent")
        assert missing is None
    finally:
        await _cleanup(redis, submission_id)


def test_otp_cache_full_result_roundtrip() -> None:
    asyncio.run(_scenario_cache_roundtrip())


async def _scenario_email_change_invalidates_old_code() -> None:
    settings = get_settings()
    redis = await _redis()
    submission_id = f"sub-otp-smoke-{uuid4().hex[:8]}"
    try:
        await otp.maybe_send_initial_code(redis, settings, submission_id, "old@example.com")
        assert await redis.exists(otp._code_key(submission_id)) == 1
        await otp.invalidate_code(redis, submission_id)
        assert await redis.exists(otp._code_key(submission_id)) == 0
        # the old (now-deleted) code can no longer verify anything
        result = await otp.verify_code(redis, submission_id, "000000")
        assert result.outcome == otp.VerifyOutcome.EXPIRED
    finally:
        await _cleanup(redis, submission_id)


def test_otp_invalidate_code_for_email_change() -> None:
    asyncio.run(_scenario_email_change_invalidates_old_code())


# ── redact_for_lock: pure, no Redis -- runs in the default (non-smoke) suite ──


def test_redact_for_lock_strips_gated_fields_keeps_first_candidate() -> None:
    redacted = otp.redact_for_lock(_result())
    assert redacted.locked is True
    assert redacted.locked_candidate_count == 1
    assert len(redacted.ranked_candidates) == 1
    assert redacted.ranked_candidates[0].university_name == "Uni A"
    # 2026-08-02 design change: #1's real justification is shown even while
    # locked -- blanking it used to render as the client's own unrelated
    # "Details unavailable" fallback, a real, confirmed bug report (reading
    # as "no data" when data existed and was simply withheld).
    assert redacted.ranked_candidates[0].justification == "Justification A"
    assert redacted.ranked_candidates[0].apply_url is None  # apply link stays gated
    assert redacted.closing_advice is None
    assert redacted.improvement_advice is None
    assert redacted.data_quality_note is None
    assert redacted.opening_message == "Opening"  # stays visible


def test_redact_for_lock_does_not_mutate_the_original() -> None:
    original = _result()
    otp.redact_for_lock(original)
    assert original.locked is False
    assert len(original.ranked_candidates) == 2
    assert original.closing_advice == "Closing advice"
