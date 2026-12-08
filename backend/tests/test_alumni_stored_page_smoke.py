"""Smoke test: server-side paging of stored alumni batches
(alumni.list_stored_page) against REAL Postgres -- tab filters, search over
batch_id / university name / course / document filename, the uploader filter,
newest-first paging, and the tab-count badges.

Seeds rows directly via SQL under a unique token so the assertions hold even
when the dev database already holds real batches (counts are checked as
deltas against a baseline taken before seeding).

Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head.
"""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.services import alumni

pytestmark = pytest.mark.smoke


async def _seed(engine: AsyncEngine, tok: str) -> dict[str, str]:
    """4 stored batches (stored_at 4,3,2,1 days ago = a,b,c,d newest first):
    a: normal, file 'transcript_{tok}.pdf'
    b: profile hard-deleted (alumni_id NULL)
    c: orphaned profile (needs sync retry)
    d: normal, course containing a literal '%' (LIKE-escape check)."""
    ids = {k: f"{k}-{tok}" for k in "abcd"}
    uni = f"uni-{tok}"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, :name)"
            ),
            {"id": uni, "name": f"Zephyr{tok} University"},
        )
        for key in "acd":
            course = "100% Pure Course" if key == "d" else "MSc Data Science"
            await conn.execute(
                text(
                    "INSERT INTO alumni_profiles (alumni_id, master_university_id, "
                    "enrolled_course, intake, degree_level, raw_success_story_text, "
                    "pinecone_status) VALUES (:aid, :uni, :course, 'Sept 2026', 'MSc', "
                    "'A real success story for the stored-page smoke test.', :ps)"
                ),
                {
                    "aid": f"alm-{ids[key]}",
                    "uni": uni,
                    "course": course,
                    "ps": "orphaned" if key == "c" else "synced",
                },
            )
        for days, key in ((4, "a"), (3, "b"), (2, "c"), (1, "d")):
            await conn.execute(
                text(
                    "INSERT INTO alumni_batches (batch_id, review_status, alumni_id, stored_at) "
                    "VALUES (:bid, 'stored', :aid, CURRENT_TIMESTAMP - make_interval(days => :d))"
                ),
                {
                    "bid": ids[key],
                    "aid": None if key == "b" else f"alm-{ids[key]}",
                    "d": days,
                },
            )
        await conn.execute(
            text(
                "INSERT INTO alumni_staging (upload_id, batch_id, original_filename) "
                "VALUES (:uid, :bid, :fn)"
            ),
            {"uid": f"up-{tok}", "bid": ids["a"], "fn": f"transcript_{tok}.pdf"},
        )
    return ids


async def _cleanup(engine: AsyncEngine, tok: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM alumni_batches WHERE batch_id LIKE :p"), {"p": f"%-{tok}"}
        )
        await conn.execute(
            text("DELETE FROM alumni_profiles WHERE alumni_id LIKE :p"), {"p": f"%-{tok}"}
        )
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": f"uni-{tok}"},
        )
    await engine.dispose()


async def _scenario() -> None:
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    tok = uuid4().hex[:8]
    try:
        before = (await alumni.list_stored_page(engine, page=1, page_size=1)).counts
        ids = await _seed(engine, tok)

        # the token is in the university name, so search isolates our 4 rows
        res = await alumni.list_stored_page(engine, page=1, page_size=3, search=tok)
        assert res.total == 4 and res.page == 1 and res.page_size == 3
        assert [b.batch_id for b in res.items] == [ids["d"], ids["c"], ids["b"]]  # newest first
        res2 = await alumni.list_stored_page(engine, page=2, page_size=3, search=tok)
        assert [b.batch_id for b in res2.items] == [ids["a"]]
        # documents come attached to the right batch
        assert [d.original_filename for d in res2.items[0].documents] == [f"transcript_{tok}.pdf"]

        # tab badges: true counts, grew by exactly what we seeded (not search-dependent)
        after = res.counts
        assert after.stored - before.stored == 4
        assert after.deleted - before.deleted == 1
        assert after.needs_retry - before.needs_retry == 1

        deleted = await alumni.list_stored_page(
            engine, page=1, page_size=10, tab="deleted", search=tok
        )
        assert [b.batch_id for b in deleted.items] == [ids["b"]]
        retry = await alumni.list_stored_page(
            engine, page=1, page_size=10, tab="needs_retry", search=tok
        )
        assert [b.batch_id for b in retry.items] == [ids["c"]]

        # search by document filename only matches batch a
        by_file = await alumni.list_stored_page(
            engine, page=1, page_size=10, search=f"transcript_{tok}"
        )
        assert [b.batch_id for b in by_file.items] == [ids["a"]]
        # LIKE wildcard in user text is literal: '100%' finds d, a bare '%' is not "match all"
        pct = await alumni.list_stored_page(engine, page=1, page_size=10, search="100% Pure")
        assert ids["d"] in [b.batch_id for b in pct.items]
        lone = await alumni.list_stored_page(
            engine,
            page=1,
            page_size=10,
            search="%",
        )
        assert ids["b"] not in [b.batch_id for b in lone.items]  # b's course is NULL (no profile)
        # uploader filter: nobody uploaded our seeds
        mine = await alumni.list_stored_page(
            engine, page=1, page_size=10, search=tok, uploaded_by_email="nobody@example.com"
        )
        assert mine.total == 0 and mine.items == []
        # a page past the end is empty, not an error
        far = await alumni.list_stored_page(engine, page=99, page_size=3, search=tok)
        assert far.items == [] and far.total == 4
    finally:
        await _cleanup(engine, tok)


def test_list_stored_page_against_real_postgres() -> None:
    asyncio.run(_scenario())
