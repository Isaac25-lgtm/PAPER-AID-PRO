"""The statements PaperAid places from the approved plan, word for word, ported from PAPER-AID
(`app/proposals/pipeline.py`: `plan_statements`, `stated_fragments`, `_introduction`). One implementation serves the
prompts (what the writer is told PaperAid places), the checks and the assembled document (audit RG15).

- objectives: the general objective, then the specific objectives;
- specific_objectives: the specific objectives only (the guide states the purpose in a section of its own);
- questions: the primary research question, then the specific questions; with hypotheses, each null hypothesis with
  its own alternative (H01/HA1, ...), and a descriptive objective's research question listed beside them, taking no
  alternative (PAPER-AID: pairing is by null hypothesis, never by list position).

A writer only introduces these statements in a sentence or two: a writer's paragraph that lists or restates them is
dropped, so the approved wording appears once."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.generator.models import ProposalPlan
from app.services.generator.rulebook import is_question

# A label a plan's own text carries ("H01:", "Ha1:"): not printed twice in a mixed plan.
_LABEL = re.compile(r"^\s*H\s*(?:0|o|₀|a|A|1)\s*\d*\s*[:.)]\s*", re.I)
# A writer's line that lists the statements rather than introducing them.
_LISTED = re.compile(r"^\s*(?:[ivx]{1,4}[.)]|\d{1,2}[.)]|h[0a]\d|to\s)", re.I)
_INTRODUCES = re.compile(r"\b(?:objectives?|questions?|hypothes[ie]s|propositions?|this study|the study)\b", re.I)
KINDS = ("objectives", "specific_objectives", "questions")


@dataclass
class Placed:
    """One block of placed statements: a sub-heading with its statements, as a list or as separate lines."""

    heading: str
    items: list[str] = field(default_factory=list)
    numbered: bool = True  # an ordered list; False: one paragraph per statement (the hypotheses' H0/HA lines)


def blocks(plan: ProposalPlan, kind: str) -> list[Placed]:
    specific = [o.strip() for o in plan.specific_objectives if o.strip()]
    if kind == "objectives":
        return [
            Placed("General Objective", [plan.purpose.strip()], numbered=False),
            Placed("Specific Objectives", specific),
        ]
    if kind == "specific_objectives":
        return [Placed("Specific Objectives", specific)]
    if kind != "questions":
        return []
    out: list[Placed] = []
    if plan.primary_question.strip():
        out.append(Placed("Primary Research Question", [plan.primary_question.strip()], numbered=False))
    questions = [q.strip() for q in plan.research_questions if q.strip()]
    if plan.questions_kind == "HYPOTHESES":
        asked = [q for q in questions if is_question(q)]

        def bare(text: str) -> str:
            return _LABEL.sub("", text) if asked else text

        alternatives = [bare(a.strip()) for a in plan.alternative_hypotheses if a.strip()]
        if asked:
            out.append(Placed("Research Questions", asked))
        lines: list[str] = []
        for i, null in enumerate((q for q in questions if not is_question(q)), start=1):
            lines.append(f"H0{i}: {bare(null)}")
            if i <= len(alternatives):
                lines.append(f"HA{i}: {alternatives[i - 1]}")
        if lines:
            out.append(Placed("Research Hypotheses", lines, numbered=False))
        return out
    label = "Research Propositions" if plan.questions_kind == "PROPOSITIONS" else "Specific Research Questions"
    out.append(Placed(label, questions))
    return out


def statements(plan: ProposalPlan, kind: str) -> list[str]:
    """Every placed statement, flat, as the writer and reviewer are told PaperAid places them."""
    return [item for block in blocks(plan, kind) for item in block.items]


def _fragments(plan: ProposalPlan) -> list[str]:
    """The opening words of every approved statement: a writer's line repeating any of them is not an introduction."""
    lines = [*statements(plan, "objectives"), *statements(plan, "questions")]
    out = []
    for line in lines:
        text = _LABEL.sub("", line).strip().lower()
        if len(text) > 20:
            out.append(text[:40])
    return out


def introduction(paragraphs: list[str], plan: ProposalPlan) -> list[str]:
    """The writer's introduction to a plan-owned section: at most two paragraphs that neither list nor restate the
    approved statements."""
    stated = _fragments(plan)
    kept = []
    for paragraph in paragraphs:
        lowered = paragraph.lower()
        if not paragraph.strip() or any(f and f in lowered for f in stated):
            continue
        if _LISTED.match(paragraph) and not (paragraph.lstrip()[:3].lower() == "to " and _INTRODUCES.search(paragraph)):
            continue
        kept.append(paragraph)
    return kept[:2]
