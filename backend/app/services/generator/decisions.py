"""Approved research decisions and what depends on them. Ported from PAPER-AID (`app/proposals/decisions.py`).

Every decision in a plan has a stable id ("O2" is the second specific objective) and a hash of its content. A
generated section records the hashes of the decisions it was written from; when the student changes an approved
decision, every section built on the old value shows "needs review". Staleness is recomputed from the current plan,
so it can never drift from the truth."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.services.generator.models import ProposalPlan


def decisions(plan: ProposalPlan) -> dict[str, Any]:
    """Decision id -> its value."""
    out: dict[str, Any] = {
        "title": plan.title,
        "problem": plan.problem,
        "purpose": plan.purpose,
        "study_type": plan.study_type,
        "design": plan.design,
        "area": plan.study_area,
        "population": plan.population,
        "sampling": [plan.sampling, plan.inclusion],
        "sample_size": {
            k: v
            for k, v in plan.sample_size.model_dump().items()
            if k not in ("design_effect", "nonresponse_rate", "adjustment_source") or v not in (None, "")
        },
        "variables": plan.variables.model_dump(),
        "theory": plan.theory,
        "scope": plan.scope,
        "timeline": plan.timeline_months,
        "questions_kind": plan.questions_kind,
        "gap": plan.research_gap.model_dump(),
        "primary_question": plan.primary_question,
        "alternatives": plan.alternative_hypotheses,
        # The whole sets: a section covering every objective changes when one is added or removed.
        "objectives_set": plan.specific_objectives,
        "questions_set": plan.research_questions,
        "alignment_set": [row.model_dump() for row in plan.alignment],
    }
    for i, objective in enumerate(plan.specific_objectives, start=1):
        out[f"O{i}"] = objective
    for i, question in enumerate(plan.research_questions, start=1):
        out[f"Q{i}"] = question
    for row in plan.alignment:
        out[f"A{row.objective}"] = row.model_dump()
    return out


def hashes(plan: ProposalPlan) -> dict[str, str]:
    return {
        key: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]
        for key, value in decisions(plan).items()
    }


_OBJECTIVES, _QUESTIONS, _ROWS = ["objectives_set"], ["questions_set"], ["alignment_set"]
_DEPENDS: dict[tuple[int, str], list[str]] = {
    (1, "intro"): ["title"],
    (1, "background"): ["title", "problem", "area"],
    (1, "problem"): ["title", "problem", "area", "population", "gap"],
    (1, "objectives"): ["purpose", *_OBJECTIVES],
    (1, "questions"): ["questions_kind", "primary_question", "alternatives", *_QUESTIONS],
    (1, "scope"): ["scope", "area", "population"],
    (1, "justification"): ["problem", "purpose", "gap"],
    (1, "significance"): ["problem", "purpose"],
    (1, "framework"): ["theory", "variables", *_OBJECTIVES],
    (1, "synopsis"): ["title"],
    (1, "conclusion"): ["problem", "purpose"],
    (2, "intro"): ["title", *_OBJECTIVES],
    (2, "theory"): ["theory", "variables"],
    (2, "gap"): ["problem", "gap", *_OBJECTIVES],
    (3, "intro"): ["title"],
    (3, "design"): ["study_type", "design", *_OBJECTIVES],
    (3, "area"): ["area"],
    (3, "sources"): ["study_type", *_ROWS],
    (3, "population"): ["population", "area"],
    (3, "sampling"): ["population", "sampling", "sample_size"],
    (3, "variables"): ["variables", *_OBJECTIVES],
    (3, "procedure"): ["design", *_ROWS],
    (3, "instruments"): ["variables", *_ROWS],
    (3, "quality"): ["design", *_ROWS],
    (3, "analysis"): ["study_type", "questions_kind", *_OBJECTIVES, *_QUESTIONS, *_ROWS],
    (3, "ethics"): ["population", "design"],
    (3, "constraints"): ["design", "sampling", "sample_size"],
    (3, "workplan"): ["timeline", "design"],
}


def depends_on(chapter: int, key: str, plan: ProposalPlan) -> list[str]:
    """The decisions a section is written from. Unknown sections depend on the whole plan."""
    if chapter == 2 and key.startswith("empirical"):
        n = key.removeprefix("empirical")
        return ["title", f"O{n}", f"Q{n}"]
    return _DEPENDS.get((chapter, key), list(decisions(plan)))


def stamp(chapter: int, key: str, plan: ProposalPlan) -> dict[str, str]:
    current = hashes(plan)
    return {d: current.get(d, "") for d in depends_on(chapter, key, plan)}


def stale(sections: list[tuple[str, dict[str, str]]], plan: ProposalPlan) -> list[str]:
    """Of (heading, stamp) pairs, the headings whose decisions have changed since they were written."""
    current = hashes(plan)
    return [heading for heading, depends in sections if any(current.get(d) != h for d, h in depends.items())]


def changed(before: ProposalPlan | None, after: ProposalPlan) -> list[str]:
    """Decision ids whose value differs between two versions of a plan."""
    if before is None:
        return list(decisions(after))
    old, new = hashes(before), hashes(after)
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
