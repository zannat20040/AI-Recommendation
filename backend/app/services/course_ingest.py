"""Applies a VERIFIED page extraction to the course catalog.

Input is a course_extraction.VerifiedPage (already guarded); output is
catalog rows. Rules (docs/adr-intake-based-courses.md):

* match by identity key; no match -> create an AI-created course (needs_review);
* NULL NEVER OVERWRITES: a field the page did not state leaves the stored value;
* A FIELD AN ADMIN EDITED BY HAND IS LOCKED: a scrape never overwrites it, the
  disagreement is reported instead (locked_skipped) -- same spirit as the alumni
  merge conflict tags;
* every changed field is stamped with its source (scrape / scrape_inherited) and
  recorded in the intake history;
* nothing here pushes or cuts over: an intake only reaches students via the
  separate push + manual cutover.
"""

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services import courses
from app.services.course_extraction import VerifiedCourse, VerifiedPage
from app.services.courses import IntakeData
from app.services.sitemap_discovery import normalize_candidate


class MergeResult(BaseModel):
    data: IntakeData
    changed: list[str]
    locked_skipped: list[str]


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def merge_scraped_data(
    current: IntakeData, provenance: dict[str, Any], proposed: IntakeData
) -> MergeResult:
    """Pure merge of scraped values into the stored intake data (see module docstring)."""
    merged = current.model_copy(deep=True)
    changed: list[str] = []
    locked: list[str] = []
    for field in IntakeData.model_fields:
        if field == "no_scholarship":
            continue  # only a human can assert "reviewed, genuinely none"
        new_value = getattr(proposed, field)
        if _is_empty(new_value):
            continue  # null never overwrites
        old_value = getattr(current, field)
        if new_value == old_value:
            continue
        entry = provenance.get(field, {})
        if entry.get("source") == "combined" and entry.get("base") == proposed.model_dump(
            mode="json"
        ).get(field):
            continue  # same as the course page said before; general facts stay joined
        if entry.get("locked"):
            locked.append(field)
            continue
        setattr(merged, field, new_value)
        changed.append(field)
    return MergeResult(data=merged, changed=changed, locked_skipped=locked)


class LockedConflict(BaseModel):
    course: str
    intake: str
    field: str


class IngestReport(BaseModel):
    courses_created: int = 0
    intakes_created: int = 0
    intakes_updated: int = 0
    intakes_unchanged: int = 0
    fields_changed: int = 0
    locked_conflicts: list[LockedConflict] = Field(default_factory=list)
    intake_ids: list[int] = Field(default_factory=list)


_LOOSE_NAME_FILLER = frozenset("in of and the".split())


def _loose_name(name: str) -> frozenset[str]:
    """A course name without filler words, so "MSc in Occupational Psychology"
    and "MSc Occupational Psychology" read as the same course on one page."""
    return frozenset(
        w for w in courses.canonical_course_name(name).split() if w not in _LOOSE_NAME_FILLER
    )


def _same_page_course(
    linked: list[courses.Course], vc: VerifiedCourse, courses_on_page: int
) -> courses.Course | None:
    """No identity match: reuse the course this page already produced before.
    A page that lists one course and had one linked course is the same course;
    otherwise the (normalised) name must agree."""
    if courses_on_page == 1 and len(linked) == 1:
        return linked[0]
    wanted = _loose_name(vc.course_name)
    named = [
        c
        for c in linked
        if _loose_name(c.course_name) == wanted
        and courses.canonical_degree_class(c.degree_level)
        == courses.canonical_degree_class(vc.degree_level)
    ]
    return named[0] if len(named) == 1 else None


async def apply_page(
    engine: AsyncEngine,
    master_university_id: str,
    page_url: str,
    verified: VerifiedPage,
    *,
    content_hash: str | None,
    source_state: str = "ok",
    actor: str | None = None,
    only_intake_ids: set[int] | None = None,
) -> IngestReport:
    """only_intake_ids (a per-intake refresh): touch ONLY those existing intakes;
    never create a course or an intake, never touch another intake the page
    also happens to describe."""
    report = IngestReport()
    normalized = normalize_candidate(page_url)
    linked = await courses.find_courses_by_source_url(engine, master_university_id, normalized)
    for vc in verified.courses:
        course = await courses.find_course_by_identity(
            engine, master_university_id, vc.course_name, vc.degree_level, vc.campus, vc.study_mode
        )
        if course is None:
            course = _same_page_course(linked, vc, len(verified.courses))
        if only_intake_ids is not None and course is None:
            continue
        if course is None:
            try:
                course = await courses.create_course(
                    engine,
                    master_university_id,
                    courses.CourseCreate(
                        course_name=vc.course_name,
                        degree_level=vc.degree_level,
                        campus=vc.campus,
                        study_mode=vc.study_mode,
                        duration=vc.duration,
                    ),
                    ai_created=True,
                )
                report.courses_created += 1
            except courses.CourseAlreadyExistsError as exc:
                # another writer created it between our lookup and insert
                course = await courses.get_course(engine, master_university_id, exc.existing_id)
        touched = False
        for vi in vc.intakes:
            intake = await courses.find_intake(
                engine, course.id, vi.intake_month, vi.intake_year, vi.intake_term
            )
            if only_intake_ids is not None and (intake is None or intake.id not in only_intake_ids):
                continue
            if intake is None:
                intake = await courses.create_intake(
                    engine,
                    master_university_id,
                    course.id,
                    courses.IntakeCreate(
                        intake_month=vi.intake_month,
                        intake_term=vi.intake_term,
                        intake_year=vi.intake_year,
                    ),
                    source="scrape",
                    actor=actor,
                )
                report.intakes_created += 1
            merge = merge_scraped_data(intake.data, intake.field_provenance, vi.data)
            label = courses.intake_label(vi.intake_month, vi.intake_term, vi.intake_year)
            report.locked_conflicts.extend(
                LockedConflict(course=vc.course_name, intake=label, field=f)
                for f in merge.locked_skipped
            )
            if merge.changed:
                inherited = {f: "scrape_inherited" for f in vi.inherited_fields}
                await courses.update_intake_data(
                    engine,
                    intake.id,
                    merge.data,
                    source="scrape",
                    actor=actor,
                    field_sources=inherited,
                )
                report.intakes_updated += 1
                report.fields_changed += len(merge.changed)
            else:
                report.intakes_unchanged += 1
            await courses.mark_intake_refresh_result(engine, intake.id, "ok")
            report.intake_ids.append(intake.id)
            touched = True
        if touched:
            await courses.upsert_course_source(
                engine,
                course.id,
                page_url,
                normalized,
                role="course_page",
                state=source_state,
                content_hash=content_hash,
            )
    return report
