"""Smoke test: the pipeline agent's own audit tables against real
Postgres. Excluded from the default run; use `pytest -m smoke`. Requires
docker compose up -d postgres and migrations at head (f1a9c3d7e825)."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.services import pipeline_agent_log

pytestmark = pytest.mark.smoke


async def _seed_user(engine, user_id: str, email: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO admin_users (user_id, email, password_hash, role_id) "
                "VALUES (:uid, :email, 'x', 'admin')"
            ),
            {"uid": user_id, "email": email},
        )


async def _seed_university(engine, university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO university_metadata (master_university_id, university_name) "
                "VALUES (:id, 'Brunel University London')"
            ),
            {"id": university_id},
        )


async def _cleanup(engine, user_id: str, university_id: str, run_id: str) -> None:
    async with engine.begin() as conn:
        # pipeline_agent_runs first -- cascades to every child audit table
        # (university_runs/stage_log/field_research_log) keyed on run_id;
        # must happen before deleting the admin_users row its own
        # `requested_by` FK references (no ON DELETE on that one, by design
        # -- a run's history should never silently lose who requested it).
        await conn.execute(text("DELETE FROM pipeline_agent_runs WHERE run_id = :r"), {"r": run_id})
        await conn.execute(
            text("DELETE FROM university_metadata WHERE master_university_id = :id"),
            {"id": university_id},
        )
        await conn.execute(text("DELETE FROM admin_users WHERE user_id = :u"), {"u": user_id})
    await engine.dispose()


async def _run_lifecycle_scenario() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    user_id = f"usr-pa-smoke-{uuid4().hex[:8]}"
    university_id = f"uni-pa-smoke-{uuid4().hex[:8]}"
    run_id = f"pa-smoke-{uuid4().hex[:8]}"
    try:
        await _seed_user(engine, user_id, f"{user_id}@example.com")
        await _seed_university(engine, university_id)

        await pipeline_agent_log.create_run(engine, run_id, "task-abc", user_id, [university_id])
        runs = await pipeline_agent_log.list_runs(engine, limit=10)
        assert any(r.run_id == run_id for r in runs)
        created = next(r for r in runs if r.run_id == run_id)
        assert created.status == "running"
        assert created.target_university_ids == [university_id]

        await pipeline_agent_log.start_university_run(engine, run_id, university_id)
        await pipeline_agent_log.write_stage_log(
            engine, run_id, "mapping", "ok", university_id, detail={"score": 97.0}
        )
        await pipeline_agent_log.write_field_research_log(
            engine,
            run_id,
            university_id,
            course_entry_id=None,  # nullable (ON DELETE SET NULL); no real course entry seeded here
            field_path="fees.tuition_annual_gbp",
            outcome="filled",
            value=24000,
            source_url="https://brunel.ac.uk/fees",
            evidence="Tuition is £24,000.",
            confidence=0.9,
        )
        await pipeline_agent_log.finish_university_run(
            engine, run_id, university_id, "done", summary={"touched": 1}
        )
        await pipeline_agent_log.finalize_run(engine, run_id, "done")

        detail = await pipeline_agent_log.get_run_detail(engine, run_id)
        assert detail.status == "done"
        assert len(detail.universities) == 1
        assert detail.universities[0].status == "done"
        assert detail.universities[0].summary == {"touched": 1}
        assert len(detail.stage_log) == 1
        assert detail.stage_log[0].stage == "mapping"
        assert detail.stage_log[0].detail == {"score": 97.0}
        assert len(detail.field_research_log) == 1
        assert detail.field_research_log[0].field_path == "fees.tuition_annual_gbp"
        assert detail.field_research_log[0].value_json == 24000
        assert detail.field_research_log[0].confidence == 0.9

        with pytest.raises(pipeline_agent_log.RunNotFoundError):
            await pipeline_agent_log.get_run_detail(engine, "pa-does-not-exist")
    finally:
        await _cleanup(engine, user_id, university_id, run_id)


def test_pipeline_agent_run_lifecycle_real_postgres() -> None:
    asyncio.run(_run_lifecycle_scenario())
