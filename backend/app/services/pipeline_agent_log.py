"""Writer/reader functions for the autonomous pipeline agent's own audit
tables (migration f1a9c3d7e825) -- pipeline_agent_runs,
pipeline_agent_university_runs, pipeline_agent_stage_log,
pipeline_agent_field_research_log. This is the only way an admin can
review what a fully-autonomous run actually did, since the run itself has
no in-flight human checkpoint -- see app.services.pipeline_agent's own
module docstring.
"""

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

RunStatus = Literal["running", "done", "failed"]
UniversityRunStatus = Literal["running", "done", "failed", "skipped_locked"]
StageOutcome = Literal["ok", "skipped", "error"]


class StageLogEntry(BaseModel):
    id: int
    master_university_id: str | None
    stage: str
    outcome: StageOutcome
    detail: dict[str, Any]
    created_at: datetime


class FieldResearchLogEntry(BaseModel):
    id: int
    master_university_id: str
    course_entry_id: int | None
    field_path: str
    outcome: str
    value_json: Any | None
    source_url: str | None
    evidence: str | None
    confidence: float | None
    created_at: datetime


class UniversityRunEntry(BaseModel):
    master_university_id: str
    status: UniversityRunStatus
    summary: dict[str, Any] | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class RunSummary(BaseModel):
    run_id: str
    celery_task_id: str
    requested_by: str
    target_university_ids: list[str]
    status: RunStatus
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class RunDetail(RunSummary):
    universities: list[UniversityRunEntry]
    stage_log: list[StageLogEntry]
    field_research_log: list[FieldResearchLogEntry]


_INSERT_RUN = text("""
    INSERT INTO pipeline_agent_runs (run_id, celery_task_id, requested_by, target_university_ids)
    VALUES (:run_id, :celery_task_id, :requested_by, :target_university_ids)
    """)

_FINALIZE_RUN = text("""
    UPDATE pipeline_agent_runs
    SET status = :status, error = :error, finished_at = CURRENT_TIMESTAMP
    WHERE run_id = :run_id
    """)

_INSERT_UNIVERSITY_RUN = text("""
    INSERT INTO pipeline_agent_university_runs (run_id, master_university_id)
    VALUES (:run_id, :master_university_id)
    """)

_FINISH_UNIVERSITY_RUN = text("""
    UPDATE pipeline_agent_university_runs
    SET status = :status, summary = CAST(:summary AS JSONB), error = :error,
        finished_at = CURRENT_TIMESTAMP
    WHERE run_id = :run_id AND master_university_id = :master_university_id
    """)

_INSERT_STAGE_LOG = text("""
    INSERT INTO pipeline_agent_stage_log (run_id, master_university_id, stage, outcome, detail)
    VALUES (:run_id, :master_university_id, :stage, :outcome, CAST(:detail AS JSONB))
    """)

_INSERT_FIELD_RESEARCH_LOG = text("""
    INSERT INTO pipeline_agent_field_research_log
        (run_id, master_university_id, course_entry_id, field_path, outcome,
         value_json, source_url, evidence, confidence)
    VALUES
        (:run_id, :master_university_id, :course_entry_id, :field_path, :outcome,
         CAST(:value_json AS JSONB), :source_url, :evidence, :confidence)
    """)

_SELECT_RUNS = text("""
    SELECT run_id, celery_task_id, requested_by, target_university_ids, status, error,
           started_at, finished_at
    FROM pipeline_agent_runs
    ORDER BY started_at DESC
    LIMIT :limit
    """)

_SELECT_ONE_RUN = text("""
    SELECT run_id, celery_task_id, requested_by, target_university_ids, status, error,
           started_at, finished_at
    FROM pipeline_agent_runs
    WHERE run_id = :run_id
    """)

_SELECT_UNIVERSITY_RUNS = text("""
    SELECT master_university_id, status, summary, error, started_at, finished_at
    FROM pipeline_agent_university_runs
    WHERE run_id = :run_id
    ORDER BY started_at
    """)

_SELECT_STAGE_LOG = text("""
    SELECT id, master_university_id, stage, outcome, detail, created_at
    FROM pipeline_agent_stage_log
    WHERE run_id = :run_id
    ORDER BY created_at
    """)

_SELECT_FIELD_RESEARCH_LOG = text("""
    SELECT id, master_university_id, course_entry_id, field_path, outcome,
           value_json, source_url, evidence, confidence, created_at
    FROM pipeline_agent_field_research_log
    WHERE run_id = :run_id
    ORDER BY created_at
    """)


class RunNotFoundError(Exception):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"pipeline agent run {run_id!r} does not exist")
        self.run_id = run_id


async def create_run(
    engine: AsyncEngine,
    run_id: str,
    celery_task_id: str,
    requested_by: str,
    target_university_ids: list[str],
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_RUN,
            {
                "run_id": run_id,
                "celery_task_id": celery_task_id,
                "requested_by": requested_by,
                "target_university_ids": target_university_ids,
            },
        )


async def finalize_run(
    engine: AsyncEngine, run_id: str, status: RunStatus, error: str | None = None
) -> None:
    async with engine.begin() as conn:
        await conn.execute(_FINALIZE_RUN, {"run_id": run_id, "status": status, "error": error})


async def start_university_run(engine: AsyncEngine, run_id: str, master_university_id: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_UNIVERSITY_RUN, {"run_id": run_id, "master_university_id": master_university_id}
        )


async def finish_university_run(
    engine: AsyncEngine,
    run_id: str,
    master_university_id: str,
    status: UniversityRunStatus,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _FINISH_UNIVERSITY_RUN,
            {
                "run_id": run_id,
                "master_university_id": master_university_id,
                "status": status,
                "summary": json.dumps(summary) if summary is not None else None,
                "error": error,
            },
        )


async def write_stage_log(
    engine: AsyncEngine,
    run_id: str,
    stage: str,
    outcome: StageOutcome,
    master_university_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_STAGE_LOG,
            {
                "run_id": run_id,
                "master_university_id": master_university_id,
                "stage": stage,
                "outcome": outcome,
                "detail": json.dumps(detail or {}),
            },
        )


async def write_field_research_log(
    engine: AsyncEngine,
    run_id: str,
    master_university_id: str,
    course_entry_id: int | None,
    field_path: str,
    outcome: str,
    value: Any | None = None,
    source_url: str | None = None,
    evidence: str | None = None,
    confidence: float | None = None,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            _INSERT_FIELD_RESEARCH_LOG,
            {
                "run_id": run_id,
                "master_university_id": master_university_id,
                "course_entry_id": course_entry_id,
                "field_path": field_path,
                "outcome": outcome,
                "value_json": json.dumps(value, default=str) if value is not None else None,
                "source_url": source_url,
                "evidence": evidence,
                "confidence": confidence,
            },
        )


def _row_to_run_summary(row: Any) -> RunSummary:
    return RunSummary(
        run_id=row.run_id,
        celery_task_id=row.celery_task_id,
        requested_by=row.requested_by,
        target_university_ids=list(row.target_university_ids),
        status=row.status,
        error=row.error,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


async def list_runs(engine: AsyncEngine, limit: int = 50) -> list[RunSummary]:
    async with engine.connect() as conn:
        rows = (await conn.execute(_SELECT_RUNS, {"limit": limit})).all()
    return [_row_to_run_summary(row) for row in rows]


async def get_run_detail(engine: AsyncEngine, run_id: str) -> RunDetail:
    async with engine.connect() as conn:
        run_row = (await conn.execute(_SELECT_ONE_RUN, {"run_id": run_id})).first()
        if run_row is None:
            raise RunNotFoundError(run_id)
        university_rows = (await conn.execute(_SELECT_UNIVERSITY_RUNS, {"run_id": run_id})).all()
        stage_rows = (await conn.execute(_SELECT_STAGE_LOG, {"run_id": run_id})).all()
        field_rows = (await conn.execute(_SELECT_FIELD_RESEARCH_LOG, {"run_id": run_id})).all()

    summary = _row_to_run_summary(run_row)
    return RunDetail(
        **summary.model_dump(),
        universities=[
            UniversityRunEntry(
                master_university_id=r.master_university_id,
                status=r.status,
                summary=r.summary,
                error=r.error,
                started_at=r.started_at,
                finished_at=r.finished_at,
            )
            for r in university_rows
        ],
        stage_log=[
            StageLogEntry(
                id=r.id,
                master_university_id=r.master_university_id,
                stage=r.stage,
                outcome=r.outcome,
                detail=r.detail,
                created_at=r.created_at,
            )
            for r in stage_rows
        ],
        field_research_log=[
            FieldResearchLogEntry(
                id=r.id,
                master_university_id=r.master_university_id,
                course_entry_id=r.course_entry_id,
                field_path=r.field_path,
                outcome=r.outcome,
                value_json=r.value_json,
                source_url=r.source_url,
                evidence=r.evidence,
                confidence=r.confidence,
                created_at=r.created_at,
            )
            for r in field_rows
        ],
    )
