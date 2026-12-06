"""Storing a generator step's result: one short transaction that writes the result AND the step's outcome together,
or nothing at all (audit RG01).

Inside the transaction, under row locks read fresh from the database (never from the session's cache):
- the step must still own its job (its attempt token); a worker that lost its lease stores nothing;
- the plan must be the version the step was asked for (RG13): a plan edited or approved meanwhile is never
  overwritten, and a chapter is never published from a superseded plan;
- a chapter's document is replaced only if it is exactly as PaperAid last left it (RG03). If the student edited it
  since, the new text becomes a separate document and their chapter is not touched. A replaced version stays in the
  document's history.

`render` turns written sections into an ordinary PaperAid Pro document: every evidence token becomes a citation of
its catalogued paper, the approved statements are placed word for word (`statements`), what the review still objects
to is printed above its section, and the chapter says plainly that it was drafted with AI (RG07). Chapter One opens
with the title page the student entered, which never reaches a model (RG21)."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentCitation, GenerationJob, Paper, ResearchProject, User
from app.services import documents
from app.services.generator import checks, pipeline, rulebook, statements
from app.services.generator.models import ProposalPlan
from app.services.generator.pipeline import CHAPTER_WORDS, Snapshot, Written

log = logging.getLogger(__name__)

PLAN_CHANGED = (
    "You changed the plan while PaperAid was working, so your version was kept and this step's result was not saved. "
    "Approve the plan and run the step again if you still need it."
)


def _now() -> datetime:
    return datetime.now(UTC)


async def locked_job(db: AsyncSession, job_id: uuid.UUID, token: uuid.UUID) -> GenerationJob | None:
    """The job, row-locked and read fresh, if this attempt still owns it."""
    job = (
        await db.execute(
            select(GenerationJob)
            .where(GenerationJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if job is None or job.attempt_token != token or job.status != "running":
        return None
    return job


async def _locked_project(db: AsyncSession, project_id: uuid.UUID) -> ResearchProject | None:
    return (
        await db.execute(
            select(ResearchProject)
            .where(ResearchProject.id == project_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


def close(
    job: GenerationJob,
    status: str,
    error: str | None,
    warnings: list[str] | None = None,
    usage: dict[str, int] | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    job.status, job.error, job.warnings = status, error, list(dict.fromkeys(warnings or []))
    job.finished_at, job.lease_expires_at, job.stage, job.attempt_token = _now(), None, "", None
    if usage is not None:
        job.usage = usage
    if result is not None:
        job.result = result


async def publish_plan(
    db: AsyncSession, job_id: uuid.UUID, token: uuid.UUID, result: pipeline.PlanResult, usage: dict[str, int]
) -> bool:
    """Store a generated plan with the step's outcome. False: the attempt no longer owns its job (nothing stored)."""
    job = await locked_job(db, job_id, token)
    if job is None:
        await db.rollback()
        return False
    project = await _locked_project(db, job.project_id)
    if project is None:
        close(job, "failed", "This proposal no longer exists.", usage=usage)
    elif project.plan_version != job.base_plan_version:
        close(job, "failed", PLAN_CHANGED, usage=usage)
    else:
        project.plan = result.plan.model_dump()
        project.plan_status = "draft"
        project.plan_version += 1
        issues = result.issues or ([] if result.approved else [pipeline.NOT_APPROVED])
        project.plan_review = {"approved": result.approved, "issues": issues}
        project.title = result.plan.title[:300] or project.title
        warnings = [*result.notes]
        if not result.approved:
            warnings.append("The plan's review raised points to check before you approve it.")
        close(job, "succeeded", None, warnings, usage)
    await db.commit()
    return True


async def publish_chapter(
    db: AsyncSession,
    job_id: uuid.UUID,
    token: uuid.UUID,
    user: User,
    snap: Snapshot,
    chapter: int,
    written: Written,
    usage: dict[str, int],
) -> bool:
    """Store a written chapter with the step's outcome. False: the attempt no longer owns its job (nothing stored)."""
    job = await locked_job(db, job_id, token)
    if job is None:
        await db.rollback()
        return False
    project = await _locked_project(db, job.project_id)
    if project is None:
        close(job, "failed", "This proposal no longer exists.", usage=usage)
        await db.commit()
        return True
    if project.plan_version != job.base_plan_version or project.plan_status != "approved" or project.plan is None:
        close(job, "failed", PLAN_CHANGED, usage=usage)
        await db.commit()
        return True
    plan = ProposalPlan.model_validate(project.plan)
    stored = dict(project.sections or {})
    entry = dict(stored.get(str(chapter)) or {})
    document = await _locked_document(db, entry.get("document_id"), user)
    edited = document is not None and document.version != entry.get("written_version")
    warnings = list(written.warnings)
    title = f"{plan.title}: Chapter {CHAPTER_WORDS[chapter]}"
    if document is None or edited:
        if edited:
            title = f"{title} (new version, {_now():%d %B %Y})"
            warnings.insert(0, f"You edited Chapter {CHAPTER_WORDS[chapter]} after PaperAid wrote it, so this version "
                               f"was saved as a separate document (\"{title}\") and your chapter was not changed. "
                               "Compare them and keep what you need.")  # fmt: skip
        target = await documents.create_document(
            db, user, title=title, doc_type="proposal", csl_style=rulebook.PRO_CITATION_STYLE, content=None,
            commit=False,
        )  # fmt: skip
    else:
        target = document
        await documents.preserve_version(db, target, user, "before_generation")
    evidence = await pipeline.project_evidence(db, project.id)
    papers = {e.id: e.paper_id for e in evidence if e.paper_id is not None}
    content, citations = render(snap, plan, chapter, written, papers, target.id)
    db.add_all(citations)
    await db.flush()
    saved = await documents.save_document(
        db, target, user, base_version=target.version, title=title, content=content, csl_style=None, doc_type=None,
        checkpoint=True, commit=False,
    )  # fmt: skip
    for paper_id in dict.fromkeys(c.paper_id for c in citations):
        paper = await db.get(Paper, paper_id)
        if paper is not None:
            await documents.add_source(db, saved, paper, commit=False)
    if length := pipeline.chapter_length_warning(snap, chapter, written):
        warnings.append(length)
    result: dict[str, Any] = {"document_id": str(saved.id), "chapter": chapter}
    if edited:
        result["separate_copy"] = True
    else:
        earlier = pipeline.stored_sections(entry)
        stored[str(chapter)] = {
            "document_id": str(saved.id),
            "written_version": saved.version,
            "sections": pipeline.section_stamps(chapter, written, plan, earlier),
        }
        project.sections = stored
    close(job, "succeeded", None, warnings, usage, result)
    await db.commit()
    return True


async def _locked_document(db: AsyncSession, document_id: object, user: User) -> Document | None:
    if not isinstance(document_id, str):
        return None
    try:
        key = uuid.UUID(document_id)
    except ValueError:
        return None
    document = (
        await db.execute(
            select(Document).where(Document.id == key).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    return document if document is not None and document.user_id == user.id else None


# --------------------------------------------------------------------------------------------------- rendering
def _text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def _heading(level: int, value: str) -> dict[str, Any]:
    return {"type": "heading", "attrs": {"level": level}, "content": [_text(value)]}


def _paragraph(inline: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "paragraph", "content": inline} if inline else {"type": "paragraph"}


def _note(value: str) -> dict[str, Any]:
    return _paragraph([{"type": "text", "text": value, "marks": [{"type": "italic"}]}])


def _ordered(items: list[str]) -> dict[str, Any]:
    return {
        "type": "orderedList",
        "content": [{"type": "listItem", "content": [_paragraph([_text(i)])]} for i in items if i.strip()],
    }


def _table(rows: list[list[str]]) -> dict[str, Any]:
    width = max(len(r) for r in rows)

    def cell(kind: str, value: str) -> dict[str, Any]:
        return {"type": kind, "content": [_paragraph([_text(value)] if value else [])]}

    out = []
    for i, row in enumerate(rows):
        padded = [*row, *([""] * (width - len(row)))]
        out.append({"type": "tableRow", "content": [cell("tableHeader" if i == 0 else "tableCell", v) for v in padded]})
    return {"type": "table", "content": out}


_RUN = re.compile(r"(?:\s*⟦E[0-9a-f]{6}(?:\|n)?⟧)+")


def _inline(
    paragraph: str, papers: dict[str, uuid.UUID], document_id: uuid.UUID, citations: list[DocumentCitation]
) -> list[dict[str, Any]]:
    """Text with each run of evidence tokens turned into one citation node of new citation records."""
    out: list[dict[str, Any]] = []
    position = 0
    for run in _RUN.finditer(paragraph):
        before = paragraph[position : run.start()]
        ids = []
        for token in checks.TOKEN.finditer(run.group(0)):
            paper_id = papers.get(token.group(1))
            if paper_id is None:
                continue
            record = DocumentCitation(id=uuid.uuid4(), document_id=document_id, paper_id=paper_id)
            citations.append(record)
            ids.append(str(record.id))
        if before:
            out.append(_text(before.rstrip() + (" " if ids else "")))
        if ids:
            out.append({"type": "citation", "attrs": {"citationIds": ids}})
        position = run.end()
    rest = paragraph[position:]
    if rest:
        out.append(_text(rest))
    return out


def title_page(snap: Snapshot, plan: ProposalPlan) -> list[dict[str, Any]]:
    """The cover, from what the student typed (stored only for this; never sent to a model or a search)."""
    page = {k: str(v).strip() for k, v in snap.title_page.items() if str(v).strip()}
    if not page:
        return []
    lines = [page.get("institution", ""), plan.title]
    programme = snap.inputs.programme
    lines.append(
        f"A research proposal submitted in partial fulfilment of the requirements for the award of {programme}"
        if programme
        else "A research proposal"
    )
    if page.get("student_name"):
        lines.append(f"By {page['student_name']}")
    if page.get("reg_number"):
        lines.append(f"Registration number: {page['reg_number']}")
    if page.get("supervisor"):
        lines.append(f"Supervisor: {page['supervisor']}")
    lines.append(page.get("submission_date", ""))
    return [_paragraph([_text(line)]) for line in lines if line] + [{"type": "horizontalRule"}]


def render(
    snap: Snapshot,
    plan: ProposalPlan,
    chapter: int,
    written: Written,
    papers: dict[str, uuid.UUID],
    document_id: uuid.UUID,
) -> tuple[dict[str, Any], list[DocumentCitation]]:
    citations: list[DocumentCitation] = []
    content: list[dict[str, Any]] = title_page(snap, plan) if chapter == 1 else []
    content += [
        _note(pipeline.AI_NOTE),
        _heading(1, f"Chapter {CHAPTER_WORDS[chapter]}: {rulebook.chapter_title(snap.rulebook_id, chapter)}"),
    ]
    for section in written.sections:
        content.append(_heading(2, f"{section.number} {section.heading}"))
        issues = written.unresolved.get(section.key)
        if issues:
            content.append(_note("PaperAid's review did not approve this section: " + "; ".join(issues)
                                 + " Check it before you use it, or ask for changes."))  # fmt: skip
        for paragraph in written.texts.get(section.key, []):
            content.append(_paragraph(_inline(paragraph, papers, document_id, citations)))
        for block in statements.blocks(plan, section.from_plan):
            content.append(_heading(3, block.heading))
            if block.numbered:
                content.append(_ordered(block.items))
            else:
                content += [_paragraph([_text(item)]) for item in block.items if item.strip()]
        table = written.tables.get(section.key)
        if section.table and table and table.rows:
            content.append(_paragraph([_text(table.caption)]))
            content.append(_table(table.rows))
    return {"type": "doc", "content": content}, citations
