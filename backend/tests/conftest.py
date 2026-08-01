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

import pytest  # noqa: E402

from app.api.routes.matching import matching_search_rate_limit  # noqa: E402
from app.api.routes.widget import submit_documents_rate_limit  # noqa: E402
from app.main import app  # noqa: E402

# Every test hitting a require_shared_secret-gated router (universities.py,
# alumni.py, pdfs.py, and student_submissions.py's own 3 routers) needs a
# TestClient sending this exact header. Tests that specifically exercise the
# gate itself (wrong/missing/unconfigured secret) monkeypatch
# client.app.state.settings.crm_shared_secret directly per-test, same as
# student_submissions.py's existing tests already do -- unaffected by this.
TEST_SHARED_SECRET = os.environ["CRM_SHARED_SECRET"]
ADMIN_AUTH_HEADERS = {"X-Shared-Secret": TEST_SHARED_SECRET}


async def _no_rate_limit() -> None:
    return None


@pytest.fixture(autouse=True)
def _bypass_rate_limits_by_default(request: pytest.FixtureRequest):
    """Rate limiting (app/services/rate_limit.py) is a cost/abuse safety net
    for real traffic, not something every unrelated test hitting
    /matching/search or /widget/submit-documents through TestClient should
    have to account for -- most tests share the same default client IP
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
    yield
    app.dependency_overrides.pop(matching_search_rate_limit, None)
    app.dependency_overrides.pop(submit_documents_rate_limit, None)
