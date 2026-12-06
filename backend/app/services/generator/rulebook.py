"""Proposal rulebooks: versioned, structured rules from an institution's research manual, kept as data. Ported from
PAPER-AID (`app/proposals/rulebook.py`). The packaged guide is Uganda Christian University's Academic Research Manual
(revised April 2018), named as such wherever it is shown (audit RG17): page bands per level, chapters and sections
with word shares, objective counts, and the general rules. A project keeps the rulebook it was created with, so a
later revision never changes a proposal already under way. Prompts receive only the rules they need, never the
whole manual.

Institution guides read from an upload (PAPER-AID's profiles) are not ported yet."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

from app.services.generator import sampling
from app.services.generator.models import Level, ProposalPlan, SectionPlan

RULEBOOKS = Path(__file__).parent / "rulebooks"
DEFAULT = "ucu-2018-v2"
# PaperAid Pro formats references with its own CSL styles, which include APA 7th edition but not APA 6th.
PRO_CITATION_STYLE = "apa"
MAX_OBJECTIVES = 8  # a hard limit for the software; the manual's two to five is a recommendation


@cache
def load(rulebook_id: str) -> dict[str, Any]:
    if not rulebook_id.replace("-", "").isalnum():
        raise ValueError("invalid rulebook id")
    packaged = RULEBOOKS / f"{rulebook_id}.json"
    if not packaged.exists():
        raise ValueError(f"unknown rulebook {rulebook_id}")
    return json.loads(packaged.read_text(encoding="utf-8"))


def summary(rulebook_id: str = DEFAULT) -> dict[str, Any]:
    """What the start page shows: levels with their page bands and objective counts, and the citation styles."""
    book = load(rulebook_id)
    levels = []
    for key, level in book["levels"].items():
        low, high = objective_range(rulebook_id, key)
        _, high_requested = objective_range(rulebook_id, key, four=True)
        levels.append({"key": key, "label": level["label"], "pages": level["pages"], "objectives": [low, high],
                       "objectives_if_asked": high_requested})  # fmt: skip
    return {"id": book["id"], "label": label(rulebook_id), "source": book["source"], "levels": levels,
            "words_per_page": book["words_per_page"], "citation_note": citation_note(rulebook_id)}  # fmt: skip


def label(rulebook_id: str) -> str:
    """The guide as it is named to students: its institution and edition, never a generic "standard" guide."""
    return str(load(rulebook_id)["source"])


def citation_note(rulebook_id: str) -> str:
    """How the guide's citation style relates to the one PaperAid formats chapters in (audit RG15)."""
    book = load(rulebook_id)
    default = book.get("default_citation", "")
    if default == "APA6":
        return ("The manual's appendix uses APA 6th edition; PaperAid formats references in APA 7th edition. Check "
                "which edition your faculty expects; you can change a chapter's style in the editor.")  # fmt: skip
    return ""


def chapter_spec(rulebook_id: str, number: int) -> dict[str, Any]:
    return next(c for c in load(rulebook_id)["chapters"] if c["number"] == number)


def chapter_title(rulebook_id: str, number: int) -> str:
    return str(chapter_spec(rulebook_id, number)["title"])


def target_words(rulebook_id: str, level: Level) -> int:
    """The whole proposal's length: the middle of the manual's page range for the level."""
    book = load(rulebook_id)
    low, high = book["levels"][level]["pages"]
    return (low + high) // 2 * book["words_per_page"]


def sections(rulebook_id: str, number: int, level: Level, plan: ProposalPlan) -> list[SectionPlan]:
    """The chapter's sections in order, with word targets. The empirical review gets one sub-section per specific
    objective, as the manual asks the review to follow the objectives."""
    spec = chapter_spec(rulebook_id, number)
    chapter_words = target_words(rulebook_id, level) * spec["share"]
    out: list[SectionPlan] = []
    for section in spec["sections"]:
        if plan.study_type in section.get("skip_for", []):
            continue  # e.g. no independent/dependent variables in a qualitative study
        words = section["words"] if "words" in section else max(60, round(chapter_words * section["share"] / 10) * 10)
        heading = section["heading"]
        if number == 1 and section["key"] == "questions" and plan.questions_kind != "QUESTIONS":
            heading = "Research Hypotheses" if plan.questions_kind == "HYPOTHESES" else "Research Propositions"
        if section.get("per_objective"):
            count = max(1, len(plan.specific_objectives))
            for i, objective in enumerate(plan.specific_objectives, start=1):
                out.append(SectionPlan(key=f"{section['key']}{i}", number="", heading=objective_heading(objective),
                                       brief=section["brief"], words=max(120, round(words / count / 10) * 10),
                                       objective=objective))  # fmt: skip
            continue
        out.append(SectionPlan(key=section["key"], number="", heading=heading, brief=section["brief"], words=words,
                               table=bool(section.get("table")), from_plan=section.get("from_plan", "")))  # fmt: skip
    return [s.model_copy(update={"number": f"{number}.{i}"}) for i, s in enumerate(out)]


def objective_heading(objective: str) -> str:
    """A sub-heading from an objective: "To assess the effect of X on Y" -> "Effect of X on Y"."""
    text = objective.strip().rstrip(".")
    leads = (
        "to examine ", "to assess ", "to establish ", "to determine ", "to investigate ", "to explore ",
        "to analyse ", "to analyze ", "to evaluate ", "to identify ", "to describe ", "to find out ", "to ",
    )  # fmt: skip
    for lead in leads:
        if text.lower().startswith(lead):
            text = text[len(lead) :]
            break
    text = text[:1].upper() + text[1:]
    return text if len(text) <= 120 else text[:117].rsplit(" ", 1)[0] + "..."


def rules_for(rulebook_id: str) -> list[dict[str, str]]:
    """The general rules every chapter follows, as sent to the model (id and requirement only)."""
    return [{"id": r["id"], "requirement": r["requirement"]} for r in load(rulebook_id)["rules"]
            if r["enforcement"] != "INFORMATIONAL"]  # fmt: skip


def objective_range(rulebook_id: str, level: str, four: bool = False) -> tuple[int, int]:
    """How many specific objectives the guide allows for this student: the handbook's two to five, within the owner's
    cap for Bachelor's, PGD and Master's (three, four when the student asks)."""
    book = load(rulebook_id)
    low, high = int(book["objectives"]["min"]), int(book["objectives"]["max"])
    cap = book.get("objectives_by_level", {}).get(level)
    if cap:
        high = min(high, int(cap["max_requested"] if four else cap["max"]))
        low = min(low, high)
    return low, high


# A research question asked in the past tense (avoided unless the study is about past events).
_PAST_AUXILIARY = {"did", "was", "were", "had"}
_PRESENT_AUXILIARY = {
    "is", "are", "does", "do", "will", "can", "could", "may", "might", "would", "should", "has", "have", "to",
}  # fmt: skip
_ADJECTIVAL = {"associated", "related", "based", "perceived", "used", "selected", "registered", "required", "skilled",
               "limited", "aged", "advanced", "need", "needed", "exposed", "vaccinated", "infected", "married",
               "employed", "unemployed", "educated", "trained", "affected"}  # fmt: skip


def past_tense(question: str) -> bool:
    words = [w.strip(".,;:?!\"'()").lower() for w in question.split()[:8]]
    if any(w in _PAST_AUXILIARY for w in words):
        return True
    if any(w in _PRESENT_AUXILIARY for w in words):
        return False
    return any(w.endswith("ed") and w not in _ADJECTIVAL for w in words[1:5])


_QUESTION_MARKS = "?？؟;"  # also the full-width, Arabic and Greek question marks
_CLOSERS = " \t\"'“”‘’»)]."
_HYPOTHESIS_LABEL = re.compile(r"^\s*[\"'“‘(]*\s*H\s*(?:0|o|₀|a|1)\s*\d*\s*[:.)]", re.I)
_ASKS = re.compile(
    r"^\s*[\"'“‘(]*\s*(?:what|which|who|whom|whose|how|why|when|where|to what extent|in what ways?|is|are|was"
    r"|were|does|do|did|can|could|should|will|would)\b",
    re.I,
)


def is_question(statement: str) -> bool:
    """Among a plan's hypotheses, a statement worded as a question: a descriptive objective's research question, which
    takes no alternative. A statement labelled as a hypothesis ("H01:", "Ha2:") never is."""
    if _HYPOTHESIS_LABEL.match(statement):
        return False
    return statement.rstrip(_CLOSERS)[-1:] in tuple(_QUESTION_MARKS) or bool(_ASKS.match(statement))


def plan_problems(rulebook_id: str, plan: ProposalPlan, level: str | None = None, four: bool = False) -> list[str]:
    """What must be fixed before a plan can be approved: code-checkable structure only."""
    book = load(rulebook_id)
    problems: list[str] = []
    objectives = [o for o in plan.specific_objectives if o.strip()]
    questions = [q for q in plan.research_questions if q.strip()]
    if not objectives:
        problems.append("Add at least one specific objective.")
    if len(objectives) > MAX_OBJECTIVES:
        problems.append(f"PaperAid supports up to {MAX_OBJECTIVES} specific objectives.")
    if level is not None and book.get("objectives_by_level"):
        low, high = objective_range(rulebook_id, level, four)
        if objectives and not low <= len(objectives) <= high:
            allowed = f"{low}" if low == high else f"{low} to {high}"
            problems.append(f"This proposal takes {allowed} specific objectives; the plan has {len(objectives)}.")
    if book.get("primary_question") and not plan.primary_question.strip():
        problems.append("The plan needs a primary research question that the specific questions support.")
    if book.get("hypothesis_pairs") and plan.questions_kind == "HYPOTHESES":
        alternatives = [a for a in plan.alternative_hypotheses if a.strip()]
        nulls = [q for q in questions if not is_question(q)]
        if not nulls:
            problems.append("A plan with hypotheses states at least one null hypothesis; word the others as research "
                            "questions, or use research questions throughout.")  # fmt: skip
        elif len(alternatives) != len(nulls):
            problems.append(f"Each null hypothesis needs its alternative hypothesis: {len(nulls)} null hypotheses, "
                            f"{len(alternatives)} alternatives. A descriptive objective stated as a question takes "
                            "none.")  # fmt: skip
    if len(questions) != len(objectives):
        problems.append(f"Each objective needs its own research question: {len(objectives)} objectives, "
                        f"{len(questions)} questions.")  # fmt: skip
    if len(objectives) != len(plan.specific_objectives) or len(questions) != len(plan.research_questions):
        problems.append("Remove empty objectives or questions.")
    for label, value in (("a title", plan.title), ("a problem statement", plan.problem), ("a purpose", plan.purpose),
                         ("a research design", plan.design), ("a scope", plan.scope)):  # fmt: skip
        if not value.strip():
            problems.append(f"The plan needs {label}.")
    if plan.study_type != "NON_EMPIRICAL" and not plan.population.strip():
        problems.append("The plan needs a study population.")
    rows = {r.objective: r for r in plan.alignment}
    for i in range(1, len(objectives) + 1):
        row = rows.get(i)
        if row is None or not (row.data.strip() and row.collection.strip() and row.analysis.strip()):
            problems.append(f"Objective {i} needs its data, collection method and analysis in the alignment table.")
    if any(r.objective < 1 or r.objective > len(objectives) for r in plan.alignment):
        problems.append("The alignment table has a row for an objective that does not exist.")
    if len(rows) != len(plan.alignment):
        problems.append("The alignment table must have exactly one row per objective; remove duplicate rows.")
    sample_problem = sampling.problems(plan.sample_size) if plan.sample_size.method != "NOT_APPLICABLE" else ""
    if sample_problem:
        problems.append(f"Sample size: {sample_problem}")
    if plan.questions_kind == "HYPOTHESES" and plan.study_type in ("QUALITATIVE", "NON_EMPIRICAL"):
        problems.append("Hypotheses are for studies with statistical testing; use research questions or propositions "
                        "for this study.")  # fmt: skip
    return problems


def plan_advice(rulebook_id: str, plan: ProposalPlan) -> list[str]:
    """The manual's recommendations the plan does not follow; shown, never blocking."""
    book = load(rulebook_id)
    advice = []
    if book.get("primary_question") and plan.questions_kind == "QUESTIONS":
        asked = [plan.primary_question, *plan.research_questions]
        if any(q.strip() and past_tense(q) for q in asked):
            advice.append("Some research questions are in the past tense; keep them in the present or future unless "
                          "the study is about past events.")  # fmt: skip
    return advice


def chapter_blockers(plan: ProposalPlan, number: int) -> list[str]:
    """Facts only the student can give, without which a chapter would have to invent them."""
    if number != 3 or plan.study_type == "NON_EMPIRICAL":
        return []
    result = sampling.assess(plan.sample_size)
    if sampling.needs_numbers(plan.study_type) and plan.sample_size.method in ("NOT_APPLICABLE", "SATURATION"):
        return ["Choose how the sample size will be determined (for example Yamane, Cochran, Krejcie and Morgan, or a "
                "census)."]  # fmt: skip
    if plan.study_type == "QUALITATIVE" and plan.sample_size.method == "NOT_APPLICABLE":
        return ["Say how many participants you expect (saturation, or a number you state) and why."]
    return [result.missing] if result.missing else []
