"""The research proposal generator (research only: Bachelor's, PGD, Master's and PhD proposals, Chapters One to Three).

Projects, plans and the sample-size calculator work without AI. Steps that write (the plan, a chapter, a revision) need
the feature switch (GENERATOR_ENABLED, off by default, audit RG25), the AI provider (DeepSeek), the AI cohort and the
generator's own queue: without them 503 AI_FEATURE_OFF / AI_NOT_CONFIGURED or 403 AI_NOT_ENABLED_FOR_ACCOUNT, never a
stand-in. Admission is bounded per student and for the whole deployment (RG04, RG09): one active step per student, an
hourly and a daily allowance, and a cap on steps running at once and per day. See docs/RESEARCH_GENERATOR_DESIGN.md."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, AppSettings
from app.db.models import Document, GenerationAdmission, GenerationJob, ResearchProject, User
from app.errors import (
    AIFeatureOff,
    AINotConfigured,
    AINotEnabledForAccount,
    AppError,
    Conflict,
    NotFound,
    RateLimited,
    ValidationFailed,
)
from app.security.auth import VerifiedUser, ai_allowed_for
from app.services import privacy
from app.services.ai.providers import llm_available
from app.services.generator import decisions, jobs, pipeline, rulebook, sampling
from app.services.generator.models import ProposalInputs, ProposalPlan, SampleSize, TitlePage
from app.services.tasks import DispatchUncertain, enqueue_generation, generation_queue_ready

log = logging.getLogger(__name__)
router = APIRouter(prefix="/generator", tags=["research generator"])

FEATURE = "The research proposal generator"
BUSY = "PaperAid is already working on one of your proposals. Wait for it to finish."
ADMISSION_LOCK = 7_301_906_244  # pg_advisory_xact_lock key serialising generator admissions (re-audit S02)


# ---------------------------------------------------------------------------------------------------- schemas
class StatusOut(BaseModel):
    ai: bool  # writing steps can run for this account
    enabled: bool  # the feature switch (GENERATOR_ENABLED)
    guide: dict[str, Any]


class ProjectIn(BaseModel):
    inputs: ProposalInputs
    title_page: TitlePage = Field(default_factory=TitlePage)


class PlanIn(BaseModel):
    plan: ProposalPlan
    base_version: int


class ApproveIn(BaseModel):
    base_version: int
    # The student read what the review raised and the standard settings PaperAid assumed (RG05, RG16).
    acknowledged: bool = False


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
    result: dict[str, Any] = Field(default_factory=dict)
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
    guide_label: str
    citation_note: str
    problems: list[str]
    advice: list[str]
    sample: SampleOut | None
    chapters: list[ChapterOut]
    active_job: JobOut | None
    jobs: list[JobOut]


# -------------------------------------------------------------------------------------------------- helpers
async def _owned(db: DB, project_id: uuid.UUID, user: User, *, lock: bool = False) -> ResearchProject:
    stmt = select(ResearchProject).where(ResearchProject.id == project_id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    project = (await db.execute(stmt)).scalar_one_or_none()
    if project is None or project.user_id != user.id:
        raise NotFound("Proposal not found.")
    return project


async def _chapter_document(db: DB, entry: dict[str, Any], user_id: uuid.UUID) -> uuid.UUID | None:
    """The chapter's document if it still exists and is the student's own (RG12: never a link to another account's)."""
    try:
        document_id = uuid.UUID(str(entry.get("document_id")))
    except ValueError:
        return None
    owner = (await db.execute(select(Document.user_id).where(Document.id == document_id))).scalar_one_or_none()
    return document_id if owner == user_id else None


async def _view(db: DB, project: ResearchProject) -> ProjectOut:
    plan = ProposalPlan.model_validate(project.plan) if project.plan else None
    inputs = ProposalInputs.model_validate(project.inputs)
    problems = rulebook.plan_problems(project.rulebook_id, plan, inputs.level, inputs.four_objectives) if plan else []
    advice = rulebook.plan_advice(project.rulebook_id, plan) if plan else []
    sample = None
    if plan:
        result = sampling.assess(plan.sample_size)
        sample = SampleOut(size=result.size, steps=result.steps, missing=result.missing)
    chapters = []
    for number in (1, 2, 3):
        entry = (project.sections or {}).get(str(number)) or {}
        stored = pipeline.stored_sections(entry)
        stamps = [(v.get("heading", ""), v.get("depends", {})) for v in stored.values() if isinstance(v, dict)]
        chapters.append(
            ChapterOut(
                number=number,
                title=rulebook.chapter_title(project.rulebook_id, number),
                document_id=await _chapter_document(db, entry, project.user_id),
                written=bool(stored),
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
        guide_label=rulebook.label(project.rulebook_id),
        citation_note=rulebook.citation_note(project.rulebook_id),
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


async def _refuse_while_running(db: DB, project: ResearchProject) -> None:
    """The plan cannot change under a running step (RG13, RG19): the step would be refused at publication anyway."""
    busy = (
        await db.execute(
            select(GenerationJob.id).where(
                GenerationJob.project_id == project.id, GenerationJob.status.in_(jobs.ACTIVE)
            )
        )
    ).first()
    if busy:
        raise Conflict("PaperAid is working on this proposal. Wait for it to finish, then edit.", code="STEP_RUNNING")


def _synced_inputs(inputs: ProposalInputs, plan: ProposalPlan) -> ProposalInputs:
    """The student's own figures live in the inputs; an edit of them in the plan updates the inputs, including
    clearing one (RG16): the population, the adjustments, and a stated participant target with its reason, which a
    regenerated plan keeps (re-audit S15). A population figure is only accepted with its source."""
    size = plan.sample_size
    if size.population is not None and not size.population_source.strip():
        raise ValidationFailed(
            "Say where the population figure comes from (for example a register or a census, with its year)."
        )
    if (size.design_effect is not None or size.nonresponse_rate is not None) and not size.adjustment_source.strip():
        raise ValidationFailed("Say where the design effect or the non-response rate comes from.")
    stated = size.method in ("SATURATION", "AUTHOR_STATED")
    return inputs.model_copy(
        update={
            "population_size": size.population,
            "population_source": size.population_source.strip() if size.population is not None else "",
            "design_effect": size.design_effect,
            "nonresponse_rate": size.nonresponse_rate,
            "sampling_adjustment_source": size.adjustment_source.strip()
            if size.design_effect is not None or size.nonresponse_rate is not None
            else "",
            # What the student saved is what is kept, including clearing it; switching to a calculated method
            # clears a stated target and its reason, so a later regeneration cannot bring them back (PA17).
            "expected_participants": size.stated if stated else None,
            "sample_rationale": size.rationale.strip() if stated and size.stated is not None else "",
        }
    )


async def _count(db: DB, *conditions: Any) -> int:
    return int(
        (await db.execute(select(func.count()).select_from(GenerationAdmission).where(*conditions))).scalar_one()
    )


async def _admit(db: DB, user: User, settings: AppSettings) -> None:
    """Admission for a writing step, per student and for the whole deployment (RG04, RG09). It runs in the same
    transaction as the job's insert, under one deployment-wide lock, so concurrent requests are decided one after
    another and the limits hold exactly (re-audit S02). The allowances count a durable ledger of admitted steps over
    rolling windows, which neither rate-limit cleanup nor deleting a proposal can shorten (S03). Nothing is counted
    for a refused request."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADMISSION_LOCK})
    running, mine_running = (
        await db.execute(
            select(func.count(), func.count().filter(GenerationJob.user_id == user.id)).where(
                GenerationJob.status.in_(jobs.ACTIVE)
            )
        )
    ).one()
    if mine_running:
        raise Conflict(BUSY, code="STEP_RUNNING")
    if running >= settings.generation_max_active:
        raise RateLimited("Many proposals are being written right now. Please try again in a few minutes.",
                          retry_after=120)  # fmt: skip
    now = datetime.now(UTC)
    if await _count(db, GenerationAdmission.created_at >= now - timedelta(days=1)) >= settings.generation_max_per_day:
        raise RateLimited("The proposal generator has reached today's limit. Please try again tomorrow.",
                          retry_after=3600)  # fmt: skip
    mine = GenerationAdmission.user_id == user.id
    if await _count(db, mine, GenerationAdmission.created_at >= now - timedelta(hours=1)) >= (
        settings.rate_limit_generation_per_hour
    ):
        raise RateLimited("You have reached the limit of writing steps for this hour. Please try again later.",
                          retry_after=900)  # fmt: skip
    if await _count(db, mine, GenerationAdmission.created_at >= now - timedelta(days=1)) >= (
        settings.rate_limit_generation_per_day
    ):
        raise RateLimited("You have reached today's limit of writing steps. Please try again tomorrow.",
                          retry_after=3600)  # fmt: skip
    db.add(GenerationAdmission(user_id=user.id, created_at=now))


# --------------------------------------------------------------------------------------------------- routes
@router.get("/status", response_model=StatusOut)
async def status(user: VerifiedUser, settings: AppSettings) -> StatusOut:
    """Whether writing steps can run for this account, and the guide's levels, page bands and objective counts."""
    enabled = settings.generator_enabled
    return StatusOut(
        ai=enabled and llm_available() and ai_allowed_for(user) and generation_queue_ready(),
        enabled=enabled,
        guide=rulebook.summary(),
    )


@router.post("/projects", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectIn, db: DB, user: VerifiedUser) -> ProjectOut:
    inputs = body.inputs
    if inputs.population_size is not None and not inputs.population_source.strip():
        raise ValidationFailed("Say where the population figure comes from.")
    project = ResearchProject(
        user_id=user.id,
        title=inputs.topic[:300],
        level=inputs.level,
        rulebook_id=rulebook.DEFAULT,
        inputs=inputs.model_dump(),
        title_page=body.title_page.model_dump(),
        plan=None,
        plan_status="none",
        plan_version=0,
        plan_review={},
        sections={},
    )
    db.add(project)
    # The title page's private values stay protected from AI on the account, even if the proposal is deleted (PA08).
    await privacy.remember(db, user.id, body.title_page.model_dump())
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
    """Deletes the proposal, its plan, evidence and steps. Its chapter documents stay in Documents. A running step
    finds its job gone and stores nothing."""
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
    await _refuse_while_running(db, project)
    inputs = ProposalInputs.model_validate(project.inputs)
    plan = body.plan
    project.inputs = _synced_inputs(inputs, plan).model_dump()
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
    await _refuse_while_running(db, project)
    inputs = ProposalInputs.model_validate(project.inputs)
    plan = ProposalPlan.model_validate(project.plan)
    problems = rulebook.plan_problems(project.rulebook_id, plan, inputs.level, inputs.four_objectives)
    if problems:
        raise ValidationFailed(
            "Fix the plan before approving it: " + " ".join(problems), details={"problems": problems}
        )
    review = project.plan_review or {}
    raised = list(review.get("issues") or [])
    # Every negative verdict, every point raised and every assumed setting is confirmed (RG05, S16).
    negative = review.get("approved") is False
    if negative and not raised:
        raised = [pipeline.NOT_APPROVED]
    if (raised or negative or plan.sampling_assumed) and not body.acknowledged:
        raise ValidationFailed(
            "Confirm that you have checked the points PaperAid's review raised and the settings it assumed.",
            details={"issues": raised, "assumed": plan.sampling_assumed},
        )
    project.plan_status = "approved"
    await db.commit()
    await db.refresh(project)
    return await _view(db, project)


@router.post("/projects/{project_id}/sample-size", response_model=SampleOut)
async def sample_size(project_id: uuid.UUID, body: SampleIn, db: DB, user: VerifiedUser) -> SampleOut:
    """The sample size from the student's own figures, calculated by code (no AI)."""
    await _owned(db, project_id, user)
    result = sampling.assess(body.sample_size)
    return SampleOut(size=result.size, steps=result.steps, missing=result.missing)


@router.post("/projects/{project_id}/jobs", response_model=JobOut, status_code=202)
async def start_job(project_id: uuid.UUID, body: JobIn, db: DB, user: VerifiedUser, settings: AppSettings) -> JobOut:
    if not settings.generator_enabled:
        raise AIFeatureOff(FEATURE)
    if not llm_available():
        raise AINotConfigured(FEATURE)
    if not ai_allowed_for(user):
        raise AINotEnabledForAccount()
    if not generation_queue_ready():
        raise AIFeatureOff(FEATURE)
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
    await _admit(db, user, settings)
    job = GenerationJob(
        project_id=project.id,
        user_id=user.id,
        kind=body.kind,
        chapter=body.chapter if body.kind != "plan" else None,
        request=body.request.strip() if body.kind == "revise" else "",
        status="queued",
        queued_at=datetime.now(UTC),
        base_plan_version=project.plan_version,
        usage={},
        result={},
    )
    db.add(job)
    try:
        await db.commit()
    except IntegrityError as exc:  # uq_generation_jobs_active_project / _active_user: a step is already running
        await db.rollback()
        raise Conflict(
            "PaperAid is already working on this proposal. Wait for it to finish.", code="STEP_RUNNING"
        ) from exc
    job_id = job.id
    try:
        await enqueue_generation(job_id)
    except DispatchUncertain:
        log.warning("generator.dispatch_uncertain", extra={"job_id": str(job_id)})  # recovery re-dispatches it
    except AppError as exc:
        await db.execute(
            update(GenerationJob)
            .where(GenerationJob.id == job_id, GenerationJob.status == "queued", GenerationJob.attempt_token.is_(None))
            .values(status="failed", error=exc.message, finished_at=datetime.now(UTC))
        )
        await db.commit()
    fresh = (
        await db.execute(
            select(GenerationJob).where(GenerationJob.id == job_id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    return JobOut.model_validate(fresh)


@router.get("/projects/{project_id}/jobs/{job_id}", response_model=JobOut)
async def get_job(project_id: uuid.UUID, job_id: uuid.UUID, db: DB, user: VerifiedUser) -> JobOut:
    await _owned(db, project_id, user)
    job = await db.get(GenerationJob, job_id)
    if job is None or job.project_id != project_id:
        raise NotFound("Step not found.")
    return JobOut.model_validate(job)
