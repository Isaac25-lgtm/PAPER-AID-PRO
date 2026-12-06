"""The research proposal generator (research only: Bachelor's, PGD, Master's and PhD proposals, Chapters One to Three).

Projects, plans and the sample-size calculator work without AI. Steps that write (the plan, a chapter, a revision) need
the AI provider (DeepSeek) and the AI cohort: without them, 503 AI_NOT_CONFIGURED or 403 AI_NOT_ENABLED_FOR_ACCOUNT,
never a stand-in. See docs/RESEARCH_GENERATOR_DESIGN.md."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, AppSettings
from app.db.models import Document, GenerationJob, ResearchProject, User
from app.errors import AINotConfigured, AINotEnabledForAccount, AppError, Conflict, NotFound, ValidationFailed
from app.security.auth import VerifiedUser, ai_allowed_for
from app.security.rate_limit import enforce_rate_limit
from app.services.ai.providers import llm_available
from app.services.generator import decisions, jobs, rulebook, sampling
from app.services.generator.models import ProposalInputs, ProposalPlan, SampleSize, TitlePage
from app.services.tasks import DispatchUncertain, enqueue_generation

log = logging.getLogger(__name__)
router = APIRouter(prefix="/generator", tags=["research generator"])

FEATURE = "The research proposal generator"
STALE_QUEUED = timedelta(minutes=40)  # a queued step no worker claimed within the task deadline never arrived


# ---------------------------------------------------------------------------------------------------- schemas
class StatusOut(BaseModel):
    ai: bool
    guide: dict[str, Any]


class ProjectIn(BaseModel):
    inputs: ProposalInputs
    title_page: TitlePage = Field(default_factory=TitlePage)


class PlanIn(BaseModel):
    plan: ProposalPlan
    base_version: int


class ApproveIn(BaseModel):
    base_version: int


class SampleIn(BaseModel):
    sample_size: SampleSize


class SampleOut(BaseModel):
    size: int | None
    steps: str
    missing: str


class JobIn(BaseModel):
    kind: Literal["plan", "chapter", "revise"]
    chapter: int | None = Field(default=None, ge=1, le=3)
    request: str = Field(default="", max_length=4000)


class JobOut(BaseModel):
    id: uuid.UUID
    kind: str
    chapter: int | None
    request: str
    status: str
    stage: str
    error: str | None
    warnings: list[str]
    created_at: datetime
    finished_at: datetime | None

    model_config = {"from_attributes": True}


class ChapterOut(BaseModel):
    number: int
    title: str
    document_id: uuid.UUID | None
    written: bool
    blockers: list[str]
    needs_review: list[str]


class ProjectSummary(BaseModel):
    id: uuid.UUID
    title: str
    level: str
    plan_status: str
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProjectOut(ProjectSummary):
    inputs: dict[str, Any]
    title_page: dict[str, Any]
    plan: dict[str, Any] | None
    plan_version: int
    plan_review: dict[str, Any]
    problems: list[str]
    advice: list[str]
    sample: SampleOut | None
    chapters: list[ChapterOut]
    active_job: JobOut | None
    jobs: list[JobOut]


# -------------------------------------------------------------------------------------------------- helpers
async def _owned(db: DB, project_id: uuid.UUID, user: User, *, lock: bool = False) -> ResearchProject:
    stmt = select(ResearchProject).where(ResearchProject.id == project_id)
    if lock:
        stmt = stmt.with_for_update()
    project = (await db.execute(stmt)).scalar_one_or_none()
    if project is None or project.user_id != user.id:
        raise NotFound("Proposal not found.")
    return project


async def _view(db: DB, project: ResearchProject) -> ProjectOut:
    plan = ProposalPlan.model_validate(project.plan) if project.plan else None
    inputs = ProposalInputs.model_validate(project.inputs)
    problems = rulebook.plan_problems(project.rulebook_id, plan, inputs.level, inputs.four_objectives) if plan else []
    advice = rulebook.plan_advice(project.rulebook_id, plan) if plan else []
    sample = None
    if plan:
        result = sampling.calculate(plan.sample_size)
        sample = SampleOut(size=result.size, steps=result.steps, missing=result.missing)
    chapters = []
    for number in (1, 2, 3):
        entry = (project.sections or {}).get(str(number)) or {}
        document_id = uuid.UUID(entry["document_id"]) if entry.get("document_id") else None
        if document_id is not None and await db.get(Document, document_id) is None:
            document_id = None  # the student deleted the chapter's document
        stamps = [(v["heading"], v.get("depends", {})) for v in (entry.get("sections") or {}).values()]
        chapters.append(
            ChapterOut(
                number=number,
                title=rulebook.chapter_title(project.rulebook_id, number),
                document_id=document_id,
                written=bool(entry.get("sections")),
                blockers=rulebook.chapter_blockers(plan, number) if plan else [],
                needs_review=decisions.stale(stamps, plan) if plan else [],
            )
        )
    recent = list(
        (
            await db.execute(
                select(GenerationJob)
                .where(GenerationJob.project_id == project.id)
                .order_by(GenerationJob.created_at.desc())
                .limit(10)
            )
        ).scalars()
    )
    active = next((j for j in recent if j.status in jobs.ACTIVE), None)
    return ProjectOut(
        id=project.id,
        title=project.title,
        level=project.level,
        plan_status=project.plan_status,
        updated_at=project.updated_at,
        inputs=project.inputs,
        title_page=project.title_page,
        plan=project.plan,
        plan_version=project.plan_version,
        plan_review=project.plan_review,
        problems=problems,
        advice=advice,
        sample=sample,
        chapters=chapters,
        active_job=JobOut.model_validate(active) if active else None,
        jobs=[JobOut.model_validate(j) for j in recent],
    )


def _check_version(project: ResearchProject, base_version: int) -> None:
    if project.plan_version != base_version:
        raise Conflict("The plan changed since you opened it. Reload to see the latest version.", code="PLAN_CHANGED")


# --------------------------------------------------------------------------------------------------- routes
@router.get("/status", response_model=StatusOut)
async def status(user: VerifiedUser) -> StatusOut:
    """Whether writing steps can run for this account, and the guide's levels, page bands and objective counts."""
    return StatusOut(ai=llm_available() and ai_allowed_for(user), guide=rulebook.summary())


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectIn, db: DB, user: VerifiedUser) -> ProjectOut:
    project = ResearchProject(
        user_id=user.id,
        title=body.inputs.topic[:300],
        level=body.inputs.level,
        rulebook_id=rulebook.DEFAULT,
        inputs=body.inputs.model_dump(),
        title_page=body.title_page.model_dump(),
        plan=None,
        plan_status="none",
        plan_version=0,
        plan_review={},
        sections={},
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return await _view(db, project)


@router.get("/projects", response_model=list[ProjectSummary])
async def list_projects(db: DB, user: VerifiedUser) -> list[ResearchProject]:
    rows = await db.execute(
        select(ResearchProject)
        .where(ResearchProject.user_id == user.id)
        .order_by(ResearchProject.updated_at.desc())
        .limit(100)
    )
    return list(rows.scalars())


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def get_project(project_id: uuid.UUID, db: DB, user: VerifiedUser) -> ProjectOut:
    return await _view(db, await _owned(db, project_id, user))


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: uuid.UUID, db: DB, user: VerifiedUser) -> Response:
    """Deletes the proposal, its plan, evidence and steps. Its chapter documents stay in Documents."""
    await _owned(db, project_id, user)
    await db.execute(
        delete(ResearchProject).where(ResearchProject.id == project_id, ResearchProject.user_id == user.id)
    )
    await db.commit()
    return Response(status_code=204)


@router.put("/projects/{project_id}/plan", response_model=ProjectOut)
async def edit_plan(project_id: uuid.UUID, body: PlanIn, db: DB, user: VerifiedUser) -> ProjectOut:
    """The student's own edit of the plan. An approved plan goes back to draft: chapters written from the old version
    show which sections need review."""
    project = await _owned(db, project_id, user, lock=True)
    if project.plan is None:
        raise Conflict("Generate a plan first.", code="NO_PLAN")
    _check_version(project, body.base_version)
    inputs = ProposalInputs.model_validate(project.inputs)
    plan = body.plan
    # Figures only the student gives stay the student's: the plan cannot introduce a population size of its own.
    if plan.sample_size.population is not None and plan.sample_size.population != inputs.population_size:
        inputs = inputs.model_copy(
            update={
                "population_size": plan.sample_size.population,
                "population_source": plan.sample_size.population_source,
            }
        )
        project.inputs = inputs.model_dump()
    project.plan = plan.model_dump()
    project.plan_status = "draft"
    project.plan_version += 1
    project.title = plan.title[:300] or project.title
    await db.commit()
    await db.refresh(project)
    return await _view(db, project)


@router.post("/projects/{project_id}/plan/approve", response_model=ProjectOut)
async def approve_plan(project_id: uuid.UUID, body: ApproveIn, db: DB, user: VerifiedUser) -> ProjectOut:
    project = await _owned(db, project_id, user, lock=True)
    if project.plan is None:
        raise Conflict("Generate a plan first.", code="NO_PLAN")
    _check_version(project, body.base_version)
    inputs = ProposalInputs.model_validate(project.inputs)
    plan = ProposalPlan.model_validate(project.plan)
    problems = rulebook.plan_problems(project.rulebook_id, plan, inputs.level, inputs.four_objectives)
    if problems:
        raise ValidationFailed(
            "Fix the plan before approving it: " + " ".join(problems), details={"problems": problems}
        )
    project.plan_status = "approved"
    await db.commit()
    await db.refresh(project)
    return await _view(db, project)


@router.post("/projects/{project_id}/sample-size", response_model=SampleOut)
async def sample_size(project_id: uuid.UUID, body: SampleIn, db: DB, user: VerifiedUser) -> SampleOut:
    """The sample size from the student's own figures, calculated by code (no AI)."""
    await _owned(db, project_id, user)
    result = sampling.calculate(body.sample_size)
    return SampleOut(size=result.size, steps=result.steps, missing=result.missing)


@router.post("/projects/{project_id}/jobs", response_model=JobOut, status_code=202)
async def start_job(project_id: uuid.UUID, body: JobIn, db: DB, user: VerifiedUser, settings: AppSettings) -> JobOut:
    if not llm_available():
        raise AINotConfigured(FEATURE)
    if not ai_allowed_for(user):
        raise AINotEnabledForAccount()
    project = await _owned(db, project_id, user)
    if body.kind != "plan":
        if body.chapter is None:
            raise ValidationFailed("Choose the chapter.")
        if project.plan_status != "approved":
            raise Conflict("Approve the plan before PaperAid writes the chapters.", code="PLAN_NOT_APPROVED")
        if body.kind == "revise" and len(body.request.strip()) < 5:
            raise ValidationFailed("Say what you would like changed.")
        if body.kind == "revise" and not ((project.sections or {}).get(str(body.chapter)) or {}).get("sections"):
            raise Conflict("Write this chapter before asking for changes.", code="CHAPTER_NOT_WRITTEN")
    await enforce_rate_limit(
        db,
        key=f"generator:{user.id}",
        limit=settings.rate_limit_generation_per_hour,
        window_seconds=3600,
        action="Writing steps",
    )
    # A queued step no worker ever claimed never arrived: close it so it cannot block the project forever.
    await db.execute(
        update(GenerationJob)
        .where(
            GenerationJob.project_id == project.id,
            GenerationJob.status == "queued",
            GenerationJob.attempt_token.is_(None),
            GenerationJob.created_at < datetime.now(UTC) - STALE_QUEUED,
        )
        .values(status="failed", error="This step never started. Please try again.", finished_at=datetime.now(UTC))
    )
    job = GenerationJob(
        project_id=project.id,
        user_id=user.id,
        kind=body.kind,
        chapter=body.chapter if body.kind != "plan" else None,
        request=body.request.strip() if body.kind == "revise" else "",
        status="queued",
    )
    db.add(job)
    try:
        await db.commit()
    except IntegrityError as exc:  # uq_generation_jobs_active_project: a step is already running
        await db.rollback()
        raise Conflict(
            "PaperAid is already working on this proposal. Wait for it to finish.", code="STEP_RUNNING"
        ) from exc
    job_id = job.id
    try:
        await enqueue_generation(job_id)
    except DispatchUncertain:
        log.warning("generator.dispatch_uncertain", extra={"job_id": str(job_id)})
    except AppError as exc:
        await db.execute(
            update(GenerationJob)
            .where(GenerationJob.id == job_id, GenerationJob.status == "queued", GenerationJob.attempt_token.is_(None))
            .values(status="failed", error=exc.message, finished_at=datetime.now(UTC))
        )
        await db.commit()
    db.expire_all()
    fresh = await db.get(GenerationJob, job_id)
    assert fresh is not None
    return JobOut.model_validate(fresh)


@router.get("/projects/{project_id}/jobs/{job_id}", response_model=JobOut)
async def get_job(project_id: uuid.UUID, job_id: uuid.UUID, db: DB, user: VerifiedUser) -> JobOut:
    await _owned(db, project_id, user)
    job = await db.get(GenerationJob, job_id)
    if job is None or job.project_id != project_id:
        raise NotFound("Step not found.")
    return JobOut.model_validate(job)
