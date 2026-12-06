"""Running generation steps in the background (Cloud Tasks in production, inline in development and tests).

Like paper processing: a job is claimed with a lease and a fencing token, so only one worker runs it and a worker that
lost its lease can never publish. A transient provider failure is retried (at most MAX_ATTEMPTS deliveries); any other
failure ends the job with a plain message. Nothing is published unless the whole step succeeded."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, GenerationJob, ResearchProject, User
from app.db.session import get_sessionmaker
from app.errors import AINotConfigured, AppError, RateLimited, UpstreamError
from app.services.generator import pipeline
from app.services.generator.models import ProposalPlan
from app.services.tasks import register_generation_runner

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
LEASE = timedelta(minutes=35)  # longer than the 30-minute task deadline
ACTIVE = ("queued", "running")


def _now() -> datetime:
    return datetime.now(UTC)


async def _claim(db: AsyncSession, job_id: uuid.UUID) -> GenerationJob | None:
    job = (
        await db.execute(select(GenerationJob).where(GenerationJob.id == job_id).with_for_update())
    ).scalar_one_or_none()
    if job is None:
        return None
    reclaimable = job.status == "running" and job.lease_expires_at is not None and job.lease_expires_at < _now()
    if job.status != "queued" and not reclaimable:
        return None
    if job.attempts >= MAX_ATTEMPTS:
        job.status, job.error, job.finished_at = "failed", "The step could not be completed. Please try again.", _now()
        await db.commit()
        return None
    job.status, job.attempts, job.attempt_token = "running", job.attempts + 1, uuid.uuid4()
    job.started_at, job.lease_expires_at, job.stage = _now(), _now() + LEASE, "Starting"
    await db.commit()
    return job


async def _still_ours(db: AsyncSession, job_id: uuid.UUID, token: uuid.UUID) -> GenerationJob | None:
    job = (
        await db.execute(select(GenerationJob).where(GenerationJob.id == job_id).with_for_update())
    ).scalar_one_or_none()
    if job is None or job.attempt_token != token or job.status != "running":
        return None
    return job


async def run_generation(job_id: uuid.UUID) -> str:
    """Returns "done", "retry" (deliver again) or "skipped" (not ours to run)."""
    async with get_sessionmaker()() as db:
        job = await _claim(db, job_id)
        if job is None:
            return "skipped"
        token = job.attempt_token
        assert token is not None
        project = await db.get(ResearchProject, job.project_id)
        user = await db.get(User, job.user_id)
        if project is None or user is None:
            await _finish(db, job_id, token, "failed", "This proposal no longer exists.")
            return "done"

        async def stage(name: str) -> None:
            await db.execute(
                update(GenerationJob)
                .where(GenerationJob.id == job_id, GenerationJob.attempt_token == token)
                .values(stage=name, lease_expires_at=_now() + LEASE)
            )
            await db.commit()

        try:
            warnings = await _execute(db, job, project, user, stage)
        except (UpstreamError, RateLimited) as exc:
            await db.rollback()
            if job.attempts < MAX_ATTEMPTS:
                await _requeue(db, job_id, token)
                return "retry"
            await _finish(db, job_id, token, "failed", exc.message)
            return "done"
        except AINotConfigured as exc:
            await db.rollback()
            await _finish(db, job_id, token, "failed", exc.message)
            return "done"
        except AppError as exc:
            await db.rollback()
            await _finish(db, job_id, token, "failed", exc.message)
            return "done"
        except Exception:
            await db.rollback()
            log.exception("generator.job_failed", extra={"job_id": str(job_id)})
            await _finish(db, job_id, token, "failed", "Something went wrong while writing. Nothing was changed.")
            return "done"
        await _finish(db, job_id, token, "succeeded", None, warnings)
        return "done"


async def _execute(
    db: AsyncSession, job: GenerationJob, project: ResearchProject, user: User, stage: pipeline.Stage
) -> list[str]:
    if job.kind == "plan":
        result = await pipeline.make_plan(db, user, project, stage)
        project.plan = result.plan.model_dump()
        project.plan_status = "draft"
        project.plan_version += 1
        project.plan_review = {"approved": result.approved, "issues": result.issues}
        project.title = result.plan.title[:300] or project.title
        await db.commit()
        return [] if result.approved else ["The plan's review raised points to check before you approve it."]

    plan = pipeline.ensure_ready(project)
    chapter = int(job.chapter or 0)
    if chapter not in (1, 2, 3):
        raise AppError("Choose chapter 1, 2 or 3.")
    stored = dict(project.sections or {})
    entry = dict(stored.get(str(chapter)) or {})
    document = await db.get(Document, entry["document_id"]) if entry.get("document_id") else None
    if document is not None and document.user_id != user.id:
        document = None
    if job.kind == "revise":
        if not entry.get("sections"):
            raise AppError("Write this chapter before asking for changes.")
        current = {key: list(value.get("texts", [])) for key, value in entry["sections"].items()}
        level_sections = pipeline.rulebook.sections(
            project.rulebook_id, chapter, project.inputs["level"], ProposalPlan.model_validate(project.plan)
        )
        only = pipeline.target_sections(job.request, level_sections)
        revised = await pipeline.write_chapter(
            db, user, project, plan, chapter, stage, only=only, current=current, request=job.request
        )
        # The whole chapter, with the revised sections replacing their earlier text.
        full = await _merged(project, plan, chapter, entry, revised)
    else:
        full = await pipeline.write_chapter(db, user, project, plan, chapter, stage)
    await stage("Putting the chapter together")
    saved = await pipeline.assemble(db, user, project, plan, chapter, full, document=document)
    stored[str(chapter)] = {"document_id": str(saved.id), "sections": pipeline.section_stamps(chapter, full, plan)}
    project.sections = stored
    await db.commit()
    return full.warnings


async def _merged(
    project: ResearchProject, plan: ProposalPlan, chapter: int, entry: dict[str, object], revised: pipeline.Written
) -> pipeline.Written:
    sections = pipeline.rulebook.sections(project.rulebook_id, chapter, project.inputs["level"], plan)
    earlier = entry.get("sections")
    earlier_texts = {k: list(v.get("texts", [])) for k, v in earlier.items()} if isinstance(earlier, dict) else {}
    texts = {s.key: revised.texts.get(s.key, earlier_texts.get(s.key, [])) for s in sections}
    return pipeline.Written(sections, texts, revised.tables, revised.warnings)


async def _requeue(db: AsyncSession, job_id: uuid.UUID, token: uuid.UUID) -> None:
    job = await _still_ours(db, job_id, token)
    if job is not None:
        job.status, job.lease_expires_at, job.stage = "queued", None, "Waiting to retry"
        await db.commit()


async def _finish(
    db: AsyncSession,
    job_id: uuid.UUID,
    token: uuid.UUID,
    status: str,
    error: str | None,
    warnings: list[str] | None = None,
) -> None:
    job = await _still_ours(db, job_id, token)
    if job is None:
        return  # another worker took over: never publish over it
    job.status, job.error, job.warnings = status, error, warnings or []
    job.finished_at, job.lease_expires_at, job.stage = _now(), None, ""
    await db.commit()


register_generation_runner(run_generation)
