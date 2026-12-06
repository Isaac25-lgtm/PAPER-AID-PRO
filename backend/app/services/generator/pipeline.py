"""The research generator's steps, ported from PAPER-AID (`app/proposals/pipeline.py`) onto PaperAid Pro.

Plan step: find evidence -> draft the plan -> critique -> finalise -> code checks and an independent review, with at
most two targeted repairs. The student then edits and approves the plan; nothing is written from an unapproved plan.

Chapter step: find more evidence for the chapter -> brief each section -> write -> code checks and review, with at most
two targeted repairs of failing sections -> assemble into an ordinary PaperAid Pro document, where every evidence token
becomes a real citation of a catalogued paper (so the editor, the 18 citation styles, the reference list and the
Word/PDF exports all apply).

Revision step ("Ask for changes"): the student's own words become the issues of a targeted repair of the sections the
request concerns; the rest of the chapter is kept, and the earlier version stays in the document's history.

Everything here goes through `get_llm`/`get_reasoning_llm` (DeepSeek): without a key, AINotConfigured. Code checks win
over any model judgement, and nothing is ever invented to fill a gap: a missing fact becomes a question or a warning."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentCitation, GenerationEvidence, ResearchProject, User
from app.errors import Conflict, ValidationFailed
from app.services import documents
from app.services.ai.providers import LLM, get_llm, get_reasoning_llm
from app.services.generator import checks, decisions, prompts, rulebook, sampling
from app.services.generator.models import ProposalInputs, ProposalPlan, SectionPlan
from app.services.papers import upsert_public_paper
from app.services.scholarly.aggregator import default_providers, federated_search
from app.services.scholarly.models import ScholarlyWork

log = logging.getLogger(__name__)

REVIEW_REPAIRS = 2  # at most two targeted repairs, each reviewed again (PAPER-AID)
NEEDS_LIMIT = {0: 6, 1: 6, 2: 8, 3: 4}  # research needs searched for the plan and each chapter
WORKS_PER_NEED = 8
FEATURE = "The research proposal generator"
CHAPTER_WORDS = {1: "One", 2: "Two", 3: "Three"}

Stage = Callable[[str], Awaitable[None]]


# ------------------------------------------------------------------------------------------- model answers
class _Need(BaseModel):
    id: str
    need: str
    query: str
    broader: str
    coveredBy: list[str]


class _Needs(BaseModel):
    needs: list[_Need]


class _Finding(BaseModel):
    work: str
    statement: str
    passage: str
    scope: str


class _Findings(BaseModel):
    findings: list[_Finding]


class _CritiqueItem(BaseModel):
    field: str
    problem: str
    proposal: str


class _Critique(BaseModel):
    items: list[_CritiqueItem]
    overall: str


class _PlanReview(BaseModel):
    approved: bool
    issues: list[str]


class _Brief(BaseModel):
    key: str
    points: list[str]
    evidence: list[str]


class _Briefs(BaseModel):
    sections: list[_Brief]


class _Table(BaseModel):
    caption: str
    rows: list[list[str]]


class _Section(BaseModel):
    key: str
    paragraphs: list[str]
    table: _Table | None


class _Sections(BaseModel):
    sections: list[_Section]


class _Grade(BaseModel):
    key: str
    grade: Literal["PASS", "PASS_WITH_WARNINGS", "REPAIR"]
    issues: list[str]
    note: str


class _Grades(BaseModel):
    sections: list[_Grade]


# ------------------------------------------------------------------------------------------------ helpers
def _payload(data: dict[str, Any]) -> str:
    return "<paper_data>\n" + json.dumps(data, ensure_ascii=False, default=str) + "\n</paper_data>"


async def _ask[M: BaseModel](llm: LLM, system: str, data: dict[str, Any], schema: type[M], max_tokens: int) -> M:
    answer, _ = await llm.generate_json(system=system, prompt=_payload(data), schema=schema, max_tokens=max_tokens)
    return answer


def evidence_id(paper_id: uuid.UUID, passage: str) -> str:
    return "E" + hashlib.sha256(f"{paper_id}|{passage}".encode()).hexdigest()[:6]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _evidence_for_model(items: list[GenerationEvidence], passages: bool = True) -> list[dict[str, str]]:
    out = []
    for item in items:
        entry = {"id": item.id, "statement": item.statement, "scope": str(item.source.get("scope", ""))}
        if passages:
            entry["sourceWords"] = item.passage
        out.append(entry)
    return out


def _library(items: list[GenerationEvidence]) -> dict[str, checks.Evidence]:
    return {i.id: checks.Evidence(i.id, i.statement, i.passage) for i in items if i.usable}


def _study(inputs: ProposalInputs) -> dict[str, Any]:
    return inputs.model_dump(exclude={"four_objectives"})


async def project_evidence(db: AsyncSession, project_id: uuid.UUID) -> list[GenerationEvidence]:
    return list(
        (
            await db.execute(
                select(GenerationEvidence)
                .where(GenerationEvidence.project_id == project_id, GenerationEvidence.usable.is_(True))
                .order_by(GenerationEvidence.created_at)
            )
        ).scalars()
    )


# ------------------------------------------------------------------------------------------------ evidence
async def gather_evidence(
    db: AsyncSession,
    user: User,
    project: ResearchProject,
    *,
    part: int,
    sections: list[SectionPlan] | None = None,
    plan: ProposalPlan | None = None,
) -> list[GenerationEvidence]:
    """New evidence for one part (0 = the plan, 1-3 = chapters). The model lists what the part needs; each need is
    searched in the scholarly databases; the model picks findings from the abstracts; code keeps a finding only if its
    passage is in the abstract word for word and the work is registered (DOI, PMID or arXiv), and catalogues the work
    so it can be cited. Nothing found is never filled in: the plan and chapters say what the evidence does not show."""
    inputs = ProposalInputs.model_validate(project.inputs)
    existing = await project_evidence(db, project.id)
    needs = await _ask(
        get_reasoning_llm(FEATURE),
        prompts.NEEDS,
        {
            "study": _study(inputs),
            "plan": plan.model_dump() if plan else None,
            "part": "plan" if part == 0 else part,
            "sections": [{"key": s.key, "heading": s.heading, "requirement": s.brief} for s in sections or []],
            "evidence": _evidence_for_model(existing, passages=False),
            "limit": NEEDS_LIMIT[part],
        },
        _Needs,
        4000,
    )
    known = {e.id for e in existing}
    added: list[GenerationEvidence] = []
    writer = get_llm(FEATURE)
    for need in [n for n in needs.needs if not n.coveredBy][: NEEDS_LIMIT[part]]:
        works = await _search(need.query) or await _search(need.broader)
        if not works:
            continue
        listed = {f"w{i}": w for i, w in enumerate(works, start=1)}
        findings = await _ask(
            writer,
            prompts.EXTRACT,
            {
                "need": need.need,
                "works": [
                    {"id": k, "title": w.title, "year": w.year, "abstract": w.abstract} for k, w in listed.items()
                ],
            },
            _Findings,
            4000,
        )
        for finding in findings.findings[:3]:
            work = listed.get(finding.work)
            if work is None or not work.abstract or len(finding.passage.split()) < 8:
                continue
            if _norm(finding.passage) not in _norm(work.abstract):
                continue  # not the source's own words: never evidence
            paper = await upsert_public_paper(db, work, created_by=user)
            item_id = evidence_id(paper.id, finding.passage)
            if item_id in known:
                continue
            item = GenerationEvidence(
                project_id=project.id,
                id=item_id,
                paper_id=paper.id,
                chapter=part,
                need=need.need,
                statement=finding.statement.strip(),
                passage=finding.passage.strip(),
                source={"title": work.title, "year": work.year, "doi": work.doi, "scope": finding.scope},
                usable=True,
            )
            db.add(item)
            known.add(item_id)
            added.append(item)
        await db.flush()
    await db.commit()
    return [*existing, *added]


async def _search(query: str) -> list[ScholarlyWork]:
    query = query.strip()
    if len(query) < 3:
        return []
    works, _ = await federated_search(query, providers=default_providers("all"), limit=WORKS_PER_NEED)
    # Only registered works can be catalogued and cited, and only an abstract can be read.
    return [w for w in works if w.abstract and (w.doi or w.pmid or w.arxiv_id)][:WORKS_PER_NEED]


# ---------------------------------------------------------------------------------------------------- plan
def _student_figures_only(plan: ProposalPlan, inputs: ProposalInputs) -> ProposalPlan:
    """A model never supplies a population size or a stated sample: those come from the student's own figures."""
    size = plan.sample_size.model_copy(
        update={
            "population": inputs.population_size,
            "population_source": inputs.population_source if inputs.population_size else "",
            "stated": inputs.expected_participants
            if plan.sample_size.method in ("SATURATION", "AUTHOR_STATED")
            else None,
            "design_effect": inputs.design_effect,
            "nonresponse_rate": inputs.nonresponse_rate,
            "adjustment_source": inputs.sampling_adjustment_source,
        }
    )
    return plan.model_copy(update={"sample_size": size})


def _confirmed_gap(plan: ProposalPlan, usable: set[str]) -> ProposalPlan:
    """The research gap rests only on confirmed evidence: any other id is removed."""
    gap = plan.research_gap.model_copy(update={"evidence": [e for e in plan.research_gap.evidence if e in usable]})
    return plan.model_copy(update={"research_gap": gap})


@dataclass
class PlanResult:
    plan: ProposalPlan
    approved: bool
    issues: list[str] = field(default_factory=list)


async def make_plan(db: AsyncSession, user: User, project: ResearchProject, stage: Stage) -> PlanResult:
    inputs = ProposalInputs.model_validate(project.inputs)
    await stage("Finding evidence")
    evidence = await gather_evidence(db, user, project, part=0)
    usable = {e.id for e in evidence}
    low, high = rulebook.objective_range(project.rulebook_id, inputs.level, inputs.four_objectives)
    base = {
        "study": _study(inputs),
        "level": inputs.level,
        "rules": rulebook.rules_for(project.rulebook_id),
        "objectiveCount": {"min": low, "max": high},
        "evidence": _evidence_for_model(evidence),
        "today": datetime.now(UTC).date().isoformat(),
    }
    lead, writer = get_reasoning_llm(FEATURE), get_llm(FEATURE)
    await stage("Drafting the plan")
    draft = await _ask(lead, prompts.PLAN, base, ProposalPlan, 12000)
    await stage("Checking the plan")
    critique = await _ask(
        writer, prompts.CRITIQUE, {**base, "kind": "plan", "draft": draft.model_dump()}, _Critique, 8000
    )
    final = await _ask(
        lead,
        prompts.FINALISE,
        {**base, "kind": "plan", "draft": draft.model_dump(), "critique": critique.model_dump()},
        ProposalPlan,
        12000,
    )

    def settle(answer: ProposalPlan) -> ProposalPlan:
        return _confirmed_gap(_student_figures_only(answer, inputs), usable)

    plan = settle(final)
    issues: list[str] = []
    for round_ in range(REVIEW_REPAIRS + 1):
        problems = rulebook.plan_problems(project.rulebook_id, plan, inputs.level, inputs.four_objectives)
        review = await _ask(
            lead,
            prompts.PLAN_REVIEW,
            {**base, "finalPlan": plan.model_dump(), "codeProblems": problems},
            _PlanReview,
            8000,
        )
        issues = list(dict.fromkeys([*problems, *review.issues]))
        if review.approved and not problems:
            return PlanResult(plan, True)
        if round_ == REVIEW_REPAIRS or not issues:
            break
        await stage("Improving the plan")
        repaired = await _ask(
            lead,
            prompts.FINALISE,
            {**base, "kind": "plan", "draft": plan.model_dump(), "objections": issues},
            ProposalPlan,
            12000,
        )
        plan = settle(repaired)
    # Not approved: kept for the student to edit, with what the review raised (PAPER-AID: never silently used).
    return PlanResult(plan, False, issues)


# ------------------------------------------------------------------------------------------------ chapters
@dataclass
class Written:
    """A chapter's sections as written (evidence tokens kept), with what is still wrong."""

    sections: list[SectionPlan]
    texts: dict[str, list[str]]
    tables: dict[str, _Table | None]
    warnings: list[str]


def _allowed_text(inputs: ProposalInputs, plan: ProposalPlan, sample_steps: str) -> str:
    """What figures may come from without a citation: the student's own inputs and plan, and the sample calculation."""
    return " ".join(
        [json.dumps(inputs.model_dump(), default=str), json.dumps(plan.model_dump(), default=str), sample_steps]
    )


def placed_statements(plan: ProposalPlan, from_plan: str) -> list[str]:
    """What PaperAid prints after the writer's introduction, word for word from the approved plan."""
    if from_plan == "objectives":
        return [f"General objective: {plan.purpose}", *plan.specific_objectives]
    if from_plan == "questions":
        statements = [f"Primary research question: {plan.primary_question}"] if plan.primary_question else []
        statements += plan.research_questions
        return statements + plan.alternative_hypotheses
    return []


def _section_items(
    sections: list[SectionPlan],
    texts: dict[str, list[str]],
    briefs: dict[str, _Brief],
    evidence: list[GenerationEvidence],
    plan: ProposalPlan,
) -> list[dict[str, Any]]:
    by_id = {e.id: e for e in evidence}
    items = []
    for s in sections:
        brief = briefs.get(s.key)
        assigned = [by_id[i] for i in (brief.evidence if brief else []) if i in by_id]
        items.append(
            {
                "key": s.key,
                "number": s.number,
                "heading": s.heading,
                "requirement": s.brief,
                "words": s.words,
                "table": s.table,
                "points": brief.points if brief else [],
                "evidence": _evidence_for_model(assigned or evidence),
                "placedByPaperAid": placed_statements(plan, s.from_plan),
                "text": texts.get(s.key, []),
            }
        )
    return items


async def write_chapter(
    db: AsyncSession,
    user: User,
    project: ResearchProject,
    plan: ProposalPlan,
    chapter: int,
    stage: Stage,
    *,
    only: set[str] | None = None,
    current: dict[str, list[str]] | None = None,
    request: str = "",
) -> Written:
    """Write a chapter (or, for a revision, repair the sections in `only` for the student's `request`)."""
    inputs = ProposalInputs.model_validate(project.inputs)
    blockers = rulebook.chapter_blockers(plan, chapter)
    if blockers:
        raise ValidationFailed(" ".join(blockers))
    all_sections = rulebook.sections(project.rulebook_id, chapter, inputs.level, plan)
    sections = [s for s in all_sections if only is None or s.key in only]
    sample = sampling.calculate(plan.sample_size) if chapter == 3 else None
    sample_steps = sample.steps if sample else ""
    allowed = _allowed_text(inputs, plan, f"{sample_steps} {sample.figures if sample else ''}")
    lead, writer = get_reasoning_llm(FEATURE), get_llm(FEATURE)
    base = {
        "plan": plan.model_dump(),
        "level": inputs.level,
        "rules": rulebook.rules_for(project.rulebook_id),
        "chapter": chapter,
        "sampleSize": sample_steps,
    }

    if request:
        evidence = await project_evidence(db, project.id)
        texts = {s.key: list((current or {}).get(s.key, [])) for s in sections}
        tables: dict[str, _Table | None] = {s.key: None for s in sections}
        briefs: dict[str, _Brief] = {}
        await stage("Making your changes")
        fixed = await _ask(
            writer,
            prompts.FIX,
            {
                **base,
                "request": request,
                "sections": [
                    {**item, "issues": [request]} for item in _section_items(sections, texts, briefs, evidence, plan)
                ],
            },
            _Sections,
            16000,
        )
        for answer in fixed.sections:
            if answer.key in texts:
                texts[answer.key], tables[answer.key] = answer.paragraphs, answer.table
    else:
        await stage("Finding evidence")
        evidence = await gather_evidence(db, user, project, part=chapter, sections=sections, plan=plan)
        await stage("Planning each section")
        brief_answer = await _ask(
            lead,
            prompts.BRIEFS,
            {
                **base,
                "sections": [
                    {"key": s.key, "heading": s.heading, "requirement": s.brief, "words": s.words, "table": s.table}
                    for s in sections
                ],
                "evidence": _evidence_for_model(evidence, passages=False),
            },
            _Briefs,
            12000,
        )
        ids = {e.id for e in evidence}
        briefs = {
            b.key: b.model_copy(update={"evidence": [i for i in b.evidence if i in ids]}) for b in brief_answer.sections
        }
        await stage("Writing")
        drafted = await _ask(
            writer,
            prompts.DRAFT,
            {**base, "sections": _section_items(sections, {}, briefs, evidence, plan)},
            _Sections,
            16000,
        )
        texts = {s.key: [] for s in sections}
        tables = {s.key: None for s in sections}
        for answer in drafted.sections:
            if answer.key in texts:
                texts[answer.key], tables[answer.key] = answer.paragraphs, answer.table

    library = _library(evidence)
    planned = {s.key for s in sections if chapter == 3 or s.from_plan}

    def problems_of(key: str) -> list[str]:
        found = checks.section_problems(texts[key], library, allowed, planned_study=key in planned)
        if not texts[key]:
            found.append("The section has no text.")
        return found

    warnings: list[str] = []
    for round_ in range(REVIEW_REPAIRS + 1):
        await stage("Reviewing")
        code = {s.key: problems_of(s.key) for s in sections}
        grades = await _ask(
            lead,
            prompts.REVIEW,
            {
                **base,
                "sections": [
                    {**item, "problems": code[item["key"]]}
                    for item in _section_items(sections, texts, briefs, evidence, plan)
                ],
            },
            _Grades,
            8000,
        )
        graded = {g.key: g for g in grades.sections}
        failing = {
            s.key: list(dict.fromkeys([*code[s.key], *(graded[s.key].issues if s.key in graded else [])]))
            for s in sections
            if code[s.key] or s.key not in graded or graded[s.key].grade == "REPAIR"
        }
        failing = {
            k: v or ["The reviewer did not approve this section; make it meet its requirement."]
            for k, v in failing.items()
        }
        notes = [
            f"{s.number} {s.heading}: {graded[s.key].note}" for s in sections if s.key in graded and graded[s.key].note
        ]
        if not failing:
            warnings += notes
            break
        if round_ == REVIEW_REPAIRS:
            warnings += notes
            for s in sections:
                if s.key in failing:
                    warnings.append(
                        f"{s.number} {s.heading} was not approved after review: " + "; ".join(failing[s.key][:3])
                    )
            break
        await stage("Improving")
        to_fix = [s for s in sections if s.key in failing]
        fixed = await _ask(
            writer,
            prompts.FIX,
            {
                **base,
                "sections": [
                    {**item, "issues": failing[item["key"]]}
                    for item in _section_items(to_fix, texts, briefs, evidence, plan)
                ],
            },
            _Sections,
            16000,
        )
        for answer in fixed.sections:
            if answer.key in failing:
                texts[answer.key] = answer.paragraphs
                if answer.table is not None:
                    tables[answer.key] = answer.table
    # Last resort: nothing untraceable is delivered.
    usable = set(library)
    texts = {k: [checks.strip_untraceable(p, usable) for p in v] for k, v in texts.items()}
    return Written(sections, texts, tables, list(dict.fromkeys(warnings)))


# ------------------------------------------------------------------------------------------------ assembly
def _text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def _heading(level: int, value: str) -> dict[str, Any]:
    return {"type": "heading", "attrs": {"level": level}, "content": [_text(value)]}


def _paragraph(inline: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "paragraph", "content": inline} if inline else {"type": "paragraph"}


def _ordered(items: list[str]) -> dict[str, Any]:
    return {
        "type": "orderedList",
        "content": [{"type": "listItem", "content": [_paragraph([_text(i)])]} for i in items if i.strip()],
    }


async def _inline(
    db: AsyncSession, document: Document, paragraph: str, papers: dict[str, uuid.UUID], cited: set[uuid.UUID]
) -> list[dict[str, Any]]:
    """Text with each run of evidence tokens turned into one citation node of real citation records."""
    out: list[dict[str, Any]] = []
    position = 0
    for run in re.finditer(r"(?:\s*⟦E[0-9a-f]{6}(?:\|n)?⟧)+", paragraph):
        before = paragraph[position : run.start()]
        ids = []
        for token in checks.TOKEN.finditer(run.group(0)):
            paper_id = papers.get(token.group(1))
            if paper_id is None:
                continue
            record = DocumentCitation(document_id=document.id, paper_id=paper_id)
            db.add(record)
            await db.flush()
            ids.append(str(record.id))
            cited.add(paper_id)
        if before:
            out.append(_text(before.rstrip() + (" " if ids else "")))
        if ids:
            out.append({"type": "citation", "attrs": {"citationIds": ids}})
        position = run.end()
    rest = paragraph[position:]
    if rest:
        out.append(_text(rest))
    return out


async def assemble(
    db: AsyncSession,
    user: User,
    project: ResearchProject,
    plan: ProposalPlan,
    chapter: int,
    written: Written,
    *,
    document: Document | None,
) -> Document:
    """The chapter as an ordinary PaperAid Pro document: headings, paragraphs with real citations, the student's
    approved objectives and questions placed word for word, and the work plan as a table. An existing chapter document
    gets a new version (the previous one stays in its history)."""
    title = f"{plan.title}: Chapter {CHAPTER_WORDS[chapter]}"
    if document is None:
        document = await documents.create_document(
            db, user, title=title, doc_type="proposal", csl_style="apa", content=None
        )
    evidence = {e.id: e for e in await project_evidence(db, project.id)}
    papers = {k: e.paper_id for k, e in evidence.items() if e.paper_id is not None}
    cited: set[uuid.UUID] = set()
    content: list[dict[str, Any]] = [
        _heading(1, f"Chapter {CHAPTER_WORDS[chapter]}: {rulebook.chapter_title(project.rulebook_id, chapter)}")
    ]
    for section in written.sections:
        content.append(_heading(2, f"{section.number} {section.heading}"))
        for paragraph in written.texts.get(section.key, []):
            content.append(_paragraph(await _inline(db, document, paragraph, papers, cited)))
        if section.from_plan == "objectives":
            content += [_heading(3, "General Objective"), _paragraph([_text(plan.purpose)])]
            content += [_heading(3, "Specific Objectives"), _ordered(plan.specific_objectives)]
        elif section.from_plan == "questions":
            if plan.primary_question:
                content += [_heading(3, "Primary Research Question"), _paragraph([_text(plan.primary_question)])]
            if plan.questions_kind == "HYPOTHESES":
                pairs = [
                    f"{null} {plan.alternative_hypotheses[i]}" if i < len(plan.alternative_hypotheses) else null
                    for i, null in enumerate(plan.research_questions)
                ]
                content += [_heading(3, "Research Hypotheses"), _ordered(pairs)]
            else:
                label = (
                    "Research Propositions" if plan.questions_kind == "PROPOSITIONS" else "Specific Research Questions"
                )
                content += [_heading(3, label), _ordered(plan.research_questions)]
        table = written.tables.get(section.key)
        if section.table and table and table.rows:
            content.append(_paragraph([_text(table.caption)]))
            content.append(_table(table.rows))
    body = {"type": "doc", "content": content}
    locked = await documents.get_owned_document(db, document.id, user, lock=True)
    saved = await documents.save_document(
        db, locked, user, base_version=locked.version, title=title, content=body, csl_style=None, doc_type=None,
        checkpoint=True,
    )  # fmt: skip
    for paper_id in cited:
        paper = await db.get(_paper_model(), paper_id)
        if paper is not None:
            await documents.add_source(db, saved, paper, commit=False)
    await db.commit()
    return saved


def _table(rows: list[list[str]]) -> dict[str, Any]:
    width = max(len(r) for r in rows)

    def cell(kind: str, value: str) -> dict[str, Any]:
        return {"type": kind, "content": [_paragraph([_text(value)] if value else [])]}

    out = []
    for i, row in enumerate(rows):
        padded = [*row, *([""] * (width - len(row)))]
        out.append({"type": "tableRow", "content": [cell("tableHeader" if i == 0 else "tableCell", v) for v in padded]})
    return {"type": "table", "content": out}


def _paper_model() -> type[Any]:
    from app.db.models import Paper

    return Paper


def section_stamps(chapter: int, written: Written, plan: ProposalPlan) -> dict[str, Any]:
    """What the project keeps about a written chapter: each section's heading, its text (with tokens, for a later
    revision) and the hashes of the decisions it was written from (for "needs review" after a plan edit)."""
    return {
        s.key: {
            "heading": f"{s.number} {s.heading}",
            "texts": written.texts.get(s.key, []),
            "depends": decisions.stamp(chapter, s.key, plan),
        }
        for s in written.sections
    }


def target_sections(request: str, sections: list[SectionPlan]) -> set[str]:
    """The sections a request names, by number ("1.3") or heading; none named means the whole chapter (PAPER-AID's
    feedback rule: a request about the whole chapter revises every section it concerns)."""
    text = request.casefold()
    named = {s.key for s in sections if re.search(rf"(?<![\d.]){re.escape(s.number)}(?![\d])", text)}
    named |= {s.key for s in sections if len(s.heading) > 4 and s.heading.casefold() in text}
    return named or {s.key for s in sections}


def ensure_ready(project: ResearchProject) -> ProposalPlan:
    if project.plan is None or project.plan_status != "approved":
        raise Conflict("Approve the plan before PaperAid writes the chapters.", code="PLAN_NOT_APPROVED")
    return ProposalPlan.model_validate(project.plan)
