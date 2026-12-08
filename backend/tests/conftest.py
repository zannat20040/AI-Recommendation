import os

# Deploy-blocking fix (universities.py/alumni.py/pdfs.py now require the same
# require_shared_secret gate student_submissions.py already used): set this
# BEFORE anything imports app.core.config, since get_settings() is
# @lru_cache'd -- whichever value is in the real process environment the
# first time it's ever called wins for the entire test session. Real
# environment variables take priority over backend/.env in pydantic-settings'
# own precedence, so this is deterministic regardless of whatever
# CRM_SHARED_SECRET happens to be set to in a real local dev .env file.
# setdefault (not a forced assignment) so a real CI environment can still
# supply its own value if it ever needs to. This must stay the first thing
# this module does -- in particular, above the app/route imports below,
# which transitively trigger get_settings() at import time.
os.environ.setdefault("CRM_SHARED_SECRET", "test-shared-secret-not-real")
os.environ.setdefault("MATCHING_WARMUP_ENABLED", "false")
os.environ.setdefault("GEMINI_SHARED_RATE_LIMIT", "false")

import pytest  # noqa: E402

from app.api.routes.admin_auth import (  # noqa: E402
    admin_login_rate_limit,
    forgot_password_rate_limit,
    reset_password_rate_limit,
)
from app.api.routes.matching import matching_search_rate_limit  # noqa: E402
from app.api.routes.widget import (  # noqa: E402
    request_report_rate_limit,
    submit_documents_rate_limit,
    submit_profile_rate_limit,
)
from app.core.admin_auth import AdminUser, get_current_admin_user  # noqa: E402
from app.main import app  # noqa: E402
from app.services import llm as llm_module  # noqa: E402

# 2026-08-03 admin-RBAC migration: universities.py/alumni.py/pdfs.py/
# admin_submissions_router no longer accept this header at all -- only
# student_submissions.py's crm_router and submissions_router still do (see
# that module's own docstring). Still needed for TestClient calls against
# those two. Tests that specifically exercise the gate itself
# (wrong/missing/unconfigured secret) monkeypatch
# client.app.state.settings.crm_shared_secret directly per-test.
TEST_SHARED_SECRET = os.environ["CRM_SHARED_SECRET"]
ADMIN_AUTH_HEADERS = {"X-Shared-Secret": TEST_SHARED_SECRET}


async def _no_rate_limit() -> None:
    return None


@pytest.fixture(autouse=True)
def _bypass_rate_limits_by_default(request: pytest.FixtureRequest):
    """Rate limiting (app/services/rate_limit.py) is a cost/abuse safety net
    for real traffic, not something every unrelated test hitting
    /matching/search, /widget/submit-documents, /widget/submit-profile,
    /widget/submissions/{id}/request-report, or /admin-auth/login through
    TestClient should have to account for -- most tests share the same
    default client IP
    (no X-Forwarded-For), so without this the real Redis-backed counter
    leaks across tests and trips based on run order/count, not on what the
    test itself is doing.

    Bypassed by default for every test. tests/test_rate_limit.py's own
    route-integration tests opt out via @pytest.mark.enforce_rate_limits
    since they specifically need the real enforcement under test."""
    if request.node.get_closest_marker("enforce_rate_limits"):
        yield
        return
    app.dependency_overrides[matching_search_rate_limit] = _no_rate_limit
    app.dependency_overrides[submit_documents_rate_limit] = _no_rate_limit
    app.dependency_overrides[submit_profile_rate_limit] = _no_rate_limit
    app.dependency_overrides[admin_login_rate_limit] = _no_rate_limit
    app.dependency_overrides[reset_password_rate_limit] = _no_rate_limit
    app.dependency_overrides[forgot_password_rate_limit] = _no_rate_limit
    app.dependency_overrides[request_report_rate_limit] = _no_rate_limit
    yield
    app.dependency_overrides.pop(matching_search_rate_limit, None)
    app.dependency_overrides.pop(submit_documents_rate_limit, None)
    app.dependency_overrides.pop(submit_profile_rate_limit, None)
    app.dependency_overrides.pop(admin_login_rate_limit, None)
    app.dependency_overrides.pop(reset_password_rate_limit, None)
    app.dependency_overrides.pop(forgot_password_rate_limit, None)
    app.dependency_overrides.pop(request_report_rate_limit, None)


_FIXTURE_ADMIN_USER = AdminUser(
    user_id="usr-test-fixture01",
    email="test-fixture-admin@example.com",
    role_id="admin",
    is_active=True,
)


async def _fake_current_admin_user() -> AdminUser:
    return _FIXTURE_ADMIN_USER


@pytest.fixture(autouse=True)
def _bypass_admin_login_by_default(request: pytest.FixtureRequest):
    """Same reasoning and same pattern as _bypass_rate_limits_by_default
    above: real per-user login (app.core.admin_auth) is not something every
    unrelated test hitting universities.py/alumni.py/pdfs.py/
    admin_submissions_router should have to construct a real session for.

    Only overrides get_current_admin_user, NOT require_permission's own
    downstream DB lookup -- the fixture user's role_id='admin' is a REAL
    role the RBAC migration seeds with every real permission, so each
    route's actual require_permission(...) check still runs for real
    against a real, fully-permissioned role. This bypasses "is someone
    logged in", never "does this role actually have this permission".

    tests/test_admin_auth.py and tests/test_admin_management.py opt out via
    @pytest.mark.enforce_admin_auth for the tests that specifically need
    real login/session/permission-denial enforcement."""
    if request.node.get_closest_marker("enforce_admin_auth"):
        yield
        return
    app.dependency_overrides[get_current_admin_user] = _fake_current_admin_user
    yield
    app.dependency_overrides.pop(get_current_admin_user, None)


@pytest.fixture(autouse=True)
def _bypass_gemini_rate_limit_by_default(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
):
    """app.services.llm's shared _gemini_rate_limiter (2026-08-05, real fix
    for the Aarhus-University 429 incident) is process-global by design --
    every GeminiStructuredLLM instance draws from the same real budget so
    call sites can't collectively exceed it. That's exactly wrong for a test
    session: dozens of unrelated tests across many files construct real
    GeminiStructuredLLM instances and would otherwise share ONE limiter's
    state, tripping real asyncio.sleep()s based on test run order/count, not
    on anything the failing test itself did.

    Swapped for a fresh, effectively-unlimited instance before every test.
    tests/test_llm.py's own rate-limiter tests opt out via
    @pytest.mark.enforce_gemini_rate_limit to exercise the real limiter."""
    if request.node.get_closest_marker("enforce_gemini_rate_limit"):
        yield
        return
    monkeypatch.setattr(
        llm_module,
        "_gemini_rate_limiter",
        llm_module.AsyncSlidingWindowRateLimiter(max_calls=10_000, period_seconds=60.0),
    )
    yield
