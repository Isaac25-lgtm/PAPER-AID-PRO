"""Running generation steps in the background (Cloud Tasks in production, inline in development and tests).

A job is claimed with a lease and a fencing token (a fresh attempt token per delivery), read from the database under
a row lock, never from the session's cache (audit RG01). The step works on a snapshot of its project and holds no
database connection while a model or a search works (RG04). Its result and its outcome are stored together by
`publish`, in one transaction, only if the attempt still owns the job; a worker that lost its lease stores nothing.

Every attempt is bounded (RG09): a ceiling on model calls across all attempts of the job, and an absolute deadline
well inside the 30-minute task deadline and the lease. At every stage the worker renews its lease, records the
provider's reported usage, and checks again that the student may still use AI (RG07): an account deactivated, a
consent withdrawn or a cohort or feature switched off stops the step before its next call.

A transient provider failure is retried (MAX_ATTEMPTS deliveries in all); a budget, a refusal or any other failure
ends the job with a plain message. `recover_generation_jobs` (maintenance, every 15 minutes) re-dispatches a job
whose worker died or whose task was lost (RG02), and gives up on one that cannot finish."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import GenerationAdmission, GenerationJob, ResearchProject, User
from app.db.session import get_sessionmaker
from app.errors import AIUnavailable, AppError, BudgetExceeded, RateLimited, UpstreamError
from app.security.auth import may_use_ai
from app.services.ai.providers import Meter, llm_available, metering
from app.services.generator import pipeline, publish, rulebook
from app.services.generator.pipeline import Snapshot
from app.services.tasks import DispatchRejected, enqueue_generation, register_generation_runner

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
LEASE = timedelta(minutes=35)  # longer than the 30-minute task deadline
ATTEMPT_SECONDS = 24 * 60  # an attempt stops itself well before Cloud Tasks' deadline and the lease
MAX_CALLS = {"plan": 30, "chapter": 40, "revise": 16}  # logical model calls, across every attempt of a job
STALE_QUEUED = timedelta(minutes=40)  # queued this long without a worker: the task was lost
GIVE_UP = timedelta(hours=3)  # a job still unfinished this long after it was asked for fails
ACTIVE = ("queued", "running")
ADMISSIONS_KEPT = timedelta(days=2)
ATTEMPT_GRACE = 60  # seconds after the call deadline for publication; still far inside the lease
OUT_OF_TIME = "This step ran out of time before it finished. Nothing was changed; please try again."
FAILED_GENERIC = "Something went wrong while writing. Nothing was changed."
NO_ACCESS = "AI features are no longer available on your account, so this step was stopped. Nothing was changed."
FEATURE_OFF = "The proposal generator is switched off at the moment, so this step was stopped. Nothing was changed."
EXPIRED = "This step could not be completed in time. Nothing was changed; please try again."


def _now() -> datetime:
    return datetime.now(UTC)


class _Superseded(Exception):
    """This attempt no longer owns its job (another delivery took over): stop without storing anything."""


class _Stopped(AppError):
    """The step may no longer run (the account, consent, cohort or a feature switch changed)."""


@dataclass(frozen=True)
class _Claim:
    """What a claimed attempt needs, captured as plain values while the job row is locked."""

    job_id: uuid.UUID
    token: uuid.UUID
    kind: str
    chapter: int | None
    request: str
    user_id: uuid.UUID
    project_id: uuid.UUID
    attempts: int
    prior_usage: dict[str, int] = field(default_factory=dict)


async def _locked(db: AsyncSession, job_id: uuid.UUID) -> GenerationJob | None:
    return (
        await db.execute(
            select(GenerationJob)
            .where(GenerationJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def _usage(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {str(k): int(v) for k, v in value.items() if isinstance(v, int) and not isinstance(v, bool)}


def _total(prior: dict[str, int], now: dict[str, int]) -> dict[str, int]:
    return {k: prior.get(k, 0) + now.get(k, 0) for k in {*prior, *now}}


async def _claim(db: AsyncSession, job_id: uuid.UUID) -> _Claim | None:
    job = await _locked(db, job_id)
    if job is None:
        await db.rollback()
        return None
    reclaimable = job.status == "running" and job.lease_expires_at is not None and job.lease_expires_at < _now()
    if job.status != "queued" and not reclaimable:
        await db.rollback()
        return None
    if job.attempts >= MAX_ATTEMPTS:
        publish.close(job, "failed", EXPIRED)
        await db.commit()
        return None
    job.status, job.attempts, job.attempt_token = "running", job.attempts + 1, uuid.uuid4()
    job.started_at, job.lease_expires_at, job.stage = _now(), _now() + LEASE, "Starting"
    claim = _Claim(
        job_id=job.id,
        token=job.attempt_token,
        kind=job.kind,
        chapter=job.chapter,
        request=job.request or "",
        user_id=job.user_id,
        project_id=job.project_id,
        attempts=job.attempts,
        prior_usage=_usage(job.usage),
    )
    await db.commit()  # the attempt (and its count) is stored before anything can fail
    return claim


async def _fresh_user(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await db.get(User, user_id, populate_existing=True)


async def _shared_user(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    """The account under a share lock: a revocation (an UPDATE of the row) waits until this transaction ends."""
    return (
        await db.execute(
            select(User).where(User.id == user_id).with_for_update(read=True).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def _refusal(user: User | None) -> str | None:
    """Why this step may not run now, or None. Checked when the step starts and at every stage (RG07)."""
    if user is None or not may_use_ai(user) or not llm_available():
        return NO_ACCESS
    if not get_settings().generator_enabled:
        return FEATURE_OFF
    return None


async def _end(
    db: AsyncSession, claim: _Claim, status: str, error: str | None, usage: dict[str, int] | None = None
) -> None:
    job = await publish.locked_job(db, claim.job_id, claim.token)
    if job is None:
        await db.rollback()
        return  # another worker took over: never write over it
    publish.close(job, status, error, usage=usage)
    await db.commit()


async def _requeue(db: AsyncSession, claim: _Claim, usage: dict[str, int]) -> bool:
    job = await publish.locked_job(db, claim.job_id, claim.token)
    if job is None:
        await db.rollback()
        return False
    job.status, job.attempt_token, job.lease_expires_at = "queued", None, None
    job.stage, job.queued_at, job.usage = "Waiting to retry", _now(), usage
    await db.commit()
    return True


async def run_generation(job_id: uuid.UUID) -> str:
    """Returns "done", "retry" (deliver again) or "skipped" (not ours to run)."""
    async with get_sessionmaker()() as db:
        claim = await _claim(db, job_id)
        if claim is None:
            return "skipped"
        project = await db.get(ResearchProject, claim.project_id, populate_existing=True)
        user = await _fresh_user(db, claim.user_id)
        if project is None or user is None:
            await _end(db, claim, "failed", "This proposal no longer exists.")
            return "done"
        if refusal := _refusal(user):
            await _end(db, claim, "failed", refusal)
            return "done"
        snap = Snapshot.of(project)
        await db.commit()
        used = claim.prior_usage.get("calls", 0)
        meter = Meter(
            max_calls=max(0, MAX_CALLS.get(claim.kind, 16) - used), deadline=time.monotonic() + ATTEMPT_SECONDS
        )

        def usage() -> dict[str, int]:
            return _total(claim.prior_usage, meter.usage())

        async def renew(name: str | None = None, *, hold: bool = False) -> None:
            """Still ours, still allowed: renew the lease and store usage (with the calls reserved so far). `hold`:
            keep the job row's lock and a share lock on the account until the caller commits its write (PA11)."""
            values: dict[str, Any] = {"lease_expires_at": _now() + LEASE, "usage": usage()}
            if name is not None:
                values["stage"] = name
            renewed = await db.execute(
                update(GenerationJob)
                .where(
                    GenerationJob.id == claim.job_id,
                    GenerationJob.attempt_token == claim.token,
                    GenerationJob.status == "running",
                )
                .values(**values)
            )
            if renewed.rowcount == 0:  # type: ignore[attr-defined]
                await db.rollback()
                raise _Superseded
            refusal = _refusal(await (_shared_user(db, claim.user_id) if hold else _fresh_user(db, claim.user_id)))
            if hold:
                if refusal:
                    await db.rollback()
                    raise _Stopped(refusal)
                return  # the caller writes, then commits, releasing both locks
            await db.commit()
            if refusal:
                raise _Stopped(refusal)

        async def stage(name: str) -> None:
            await renew(name)

        # A provider's own retries (transport errors, 429, 5xx, a malformed answer) ask again before each new
        # request: an account revoked mid-call gets no further dispatch (PA11).
        meter.before_retry = renew

        try:
            # One absolute deadline for the whole attempt, whatever it is waiting for (re-audit S09).
            with metering(meter), pipeline.checkpoints(renew):
                async with asyncio.timeout(ATTEMPT_SECONDS + ATTEMPT_GRACE):
                    stored = await _execute(db, claim, user, snap, stage, usage)
        except _Superseded:
            return "skipped"
        except TimeoutError:
            await db.rollback()
            await _end(db, claim, "failed", OUT_OF_TIME, usage())
            return "done"
        except (UpstreamError, RateLimited) as exc:
            await db.rollback()
            if claim.attempts < MAX_ATTEMPTS and (meter.seconds_left() or 0) > 60:
                if await _requeue(db, claim, usage()):
                    return "retry"
                return "skipped"
            await _end(db, claim, "failed", exc.message, usage())
            return "done"
        except (BudgetExceeded, AIUnavailable, AppError) as exc:
            await db.rollback()
            await _end(db, claim, "failed", exc.message, usage())
            return "done"
        except Exception:
            await db.rollback()
            log.exception("generator.job_failed", extra={"job_id": str(job_id)})
            await _end(db, claim, "failed", FAILED_GENERIC, usage())
            return "done"
        return "done" if stored else "skipped"


async def _execute(
    db: AsyncSession,
    claim: _Claim,
    user: User,
    snap: Snapshot,
    stage: Callable[[str], Awaitable[None]],
    usage: Callable[[], dict[str, int]],
) -> bool:
    """Run the step and publish its result. False: the attempt lost its job before publishing (nothing stored)."""
    if claim.kind == "plan":
        result = await pipeline.make_plan(db, user, snap, stage)
        await stage("Saving the plan")
        return await publish.publish_plan(db, claim.job_id, claim.token, result, usage())

    plan = pipeline.ensure_ready(snap)
    chapter = int(claim.chapter or 0)
    if chapter not in (1, 2, 3):
        raise AppError("Choose chapter 1, 2 or 3.")
    if claim.kind == "revise":
        entry = snap.sections.get(str(chapter)) or {}
        earlier = pipeline.stored_sections(entry)
        if not earlier:
            raise AppError("Write this chapter before asking for changes.")
        current = {key: list(value.get("texts", [])) for key, value in earlier.items() if isinstance(value, dict)}
        sections = rulebook.sections(snap.rulebook_id, chapter, snap.inputs.level, plan)
        only = pipeline.target_sections(claim.request, sections)
        revised = await pipeline.write_chapter(
            db, user, snap, plan, chapter, stage, only=only, current=current, request=claim.request
        )
        written = pipeline.merge(snap, plan, chapter, revised)
    else:
        written = await pipeline.write_chapter(db, user, snap, plan, chapter, stage)
    await stage("Putting the chapter together")
    return await publish.publish_chapter(db, claim.job_id, claim.token, user, snap, chapter, written, usage())


# ------------------------------------------------------------------------------------------------ recovery
async def recover_generation_jobs(db: AsyncSession) -> int:
    """Jobs whose worker died (an expired lease) or whose task was lost (queued too long) are queued again and
    re-dispatched under a new task name; a job past its attempts or GIVE_UP fails with a plain message (RG02).
    Returns how many jobs were recovered or closed. Also drops admission records older than the longest allowance
    window (two days kept; re-audit S03)."""
    now = _now()
    await db.execute(delete(GenerationAdmission).where(GenerationAdmission.created_at < now - ADMISSIONS_KEPT))
    await db.commit()
    candidates = (
        (
            await db.execute(
                select(GenerationJob.id).where(
                    or_(
                        (GenerationJob.status == "running") & (GenerationJob.lease_expires_at < now),
                        (GenerationJob.status == "queued") & (GenerationJob.queued_at < now - STALE_QUEUED),
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    await db.commit()
    handled = 0
    for job_id in candidates:
        job = await _locked(db, job_id)
        if job is None or job.status not in ACTIVE:
            await db.rollback()
            continue
        expired = job.status == "running" and job.lease_expires_at is not None and job.lease_expires_at < now
        stale = job.status == "queued" and job.queued_at is not None and job.queued_at < now - STALE_QUEUED
        if not (expired or stale):
            await db.rollback()  # it moved on since the sweep looked
            continue
        if job.attempts >= MAX_ATTEMPTS or job.created_at < now - GIVE_UP:
            publish.close(job, "failed", EXPIRED)
            await db.commit()
            handled += 1
            continue
        job.status, job.attempt_token, job.lease_expires_at = "queued", None, None
        job.stage, job.queued_at = "Waiting to retry", now
        await db.commit()
        try:
            await enqueue_generation(job_id, redispatch=True)
        except DispatchRejected:
            locked = await _locked(db, job_id)
            if locked is not None and locked.status == "queued":
                publish.close(locked, "failed", EXPIRED)
            await db.commit()
        except UpstreamError:
            log.warning("generator.redispatch_uncertain", extra={"job_id": str(job_id)})  # the next sweep checks
        handled += 1
    return handled


register_generation_runner(run_generation)
