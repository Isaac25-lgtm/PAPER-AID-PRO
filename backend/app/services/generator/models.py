"""The research proposal generator's data: what the student tells PaperAid, and the plan every chapter is written
from. Ported from PAPER-AID (`app/proposals/models.py`); the methods contract and concept papers are left out
(off or deferred there too). Field limits are kept exactly, because the prompts and checks rely on them."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.services.scholarly.models import Subject

Level = Literal["BACHELORS", "PGD", "MASTERS", "PHD"]
StudyType = Literal["QUANTITATIVE", "QUALITATIVE", "MIXED", "SECONDARY", "NON_EMPIRICAL"]
QuestionsKind = Literal["QUESTIONS", "HYPOTHESES", "PROPOSITIONS"]
LEVELS: tuple[Level, ...] = ("BACHELORS", "PGD", "MASTERS", "PHD")


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


class ProposalInputs(BaseModel):
    """What the student tells PaperAid about the study. Sent to the AI model, so it never holds the student's name or
    registration number (those are on `TitlePage`)."""

    topic: str = Field(min_length=10, max_length=300)
    level: Level
    programme: str = Field(default="", max_length=150)
    faculty: str = Field(default="", max_length=150)
    study_area: str = Field(default="", max_length=200)
    population: str = Field(default="", max_length=200)
    study_type: StudyType | None = None  # None: not sure yet; the plan proposes one
    # The broad field: which scholarly databases the evidence is searched in, with their subject filters (RG17).
    subject: Subject = "all"
    notes: str = Field(default="", max_length=4000)  # concept summary, supervisor guidance, anything already decided
    # The student's own figures, entered as such: the only accepted source of a population size or a stated sample.
    population_size: int | None = Field(default=None, ge=1, le=100_000_000)
    population_source: str = Field(default="", max_length=300)
    expected_participants: int | None = Field(default=None, ge=1, le=1_000_000)
    # Why that number is enough (saturation or a stated number): the student's reason, kept with the figure.
    sample_rationale: str = Field(default="", max_length=600)
    design_effect: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    nonresponse_rate: float | None = Field(default=None, ge=0, lt=1, allow_inf_nan=False)
    sampling_adjustment_source: str = Field(default="", max_length=300)
    # Bachelor's, Postgraduate Diploma and Master's: three specific objectives, four only when the student asks
    # (owner decision in PAPER-AID, 2026-10-08); PhD follows the guide's two to five.
    four_objectives: bool = False

    @field_validator("topic", "programme", "faculty", "study_area", "population")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return _clean(value)


class TitlePage(BaseModel):
    """Only printed on the title page. Never sent to an AI model or a search."""

    student_name: str = Field(default="", max_length=120)
    reg_number: str = Field(default="", max_length=60)
    supervisor: str = Field(default="", max_length=160)
    submission_date: str = Field(default="", max_length=40)  # as printed, e.g. "October 2026"
    institution: str = Field(default="", max_length=160)  # the student's own institution, as printed


class Variables(BaseModel):
    independent: list[str] = []
    dependent: list[str] = []
    intervening: list[str] = []


class AlignmentRow(BaseModel):
    """One row of the objective-to-method matrix: how an objective will be answered."""

    objective: int  # 1-based position in `specific_objectives`
    data: str = Field(max_length=800)
    collection: str = Field(max_length=800)
    analysis: str = Field(max_length=1000)


SampleMethod = Literal["YAMANE", "COCHRAN", "KREJCIE_MORGAN", "CENSUS", "SATURATION", "AUTHOR_STATED", "NOT_APPLICABLE"]


class SampleSize(BaseModel):
    """How the sample size is reached. Every figure is the student's: PaperAid calculates the size from them
    (`sampling.calculate`) and never supplies a population size itself."""

    method: SampleMethod = "NOT_APPLICABLE"
    population: int | None = Field(default=None, ge=1, le=100_000_000)  # the accessible population N
    population_source: str = Field(default="", max_length=300)
    margin: float = Field(default=0.05, gt=0, lt=0.5)
    confidence: Literal[90, 95, 99] = 95
    proportion: float = Field(default=0.5, gt=0, lt=1)
    stated: int | None = Field(default=None, ge=1, le=1_000_000)
    rationale: str = Field(default="", max_length=600)
    design_effect: float | None = Field(default=None, gt=0, le=100, allow_inf_nan=False)
    nonresponse_rate: float | None = Field(default=None, ge=0, lt=1, allow_inf_nan=False)
    adjustment_source: str = Field(default="", max_length=300)


class ResearchGap(BaseModel):
    """What the confirmed evidence shows, what it leaves unanswered here, and how the objectives answer it.
    `evidence` holds only ids of confirmed evidence; code removes any other."""

    known: str = Field(default="", max_length=1000)
    missing: str = Field(default="", max_length=800)
    contribution: str = Field(default="", max_length=600)
    evidence: list[str] = []


class ProposalPlan(BaseModel):
    """The research logic every chapter is written from. Drafted by the AI, then edited and approved by the student;
    chapters are only written from an approved plan. Each decision has a stable id (`decisions`), so a change can be
    traced to the sections it affects."""

    title: str = Field(max_length=300)
    problem: str = Field(max_length=2000)
    purpose: str = Field(max_length=600)  # the general objective
    specific_objectives: list[str]
    questions_kind: QuestionsKind = "QUESTIONS"
    research_questions: list[str]  # or hypotheses / propositions, one per objective
    primary_question: str = Field(default="", max_length=600)
    alternative_hypotheses: list[str] = []
    study_type: StudyType
    design: str = Field(max_length=600)
    study_area: str = Field(default="", max_length=400)
    population: str = Field(default="", max_length=400)
    sampling: str = Field(default="", max_length=800)
    sample_size: SampleSize = Field(default_factory=SampleSize)
    inclusion: str = Field(default="", max_length=600)
    variables: Variables = Field(default_factory=Variables)
    alignment: list[AlignmentRow] = []
    theory: str = Field(default="", max_length=800)
    scope: str = Field(max_length=800)
    timeline_months: int = Field(default=6, ge=1, le=48)
    research_gap: ResearchGap = Field(default_factory=ResearchGap)
    gaps: list[str] = []  # where the evidence found so far is thin
    questions_for_student: list[str] = []  # what the student should confirm or decide
    sampling_assumed: list[str] = []  # standard settings PaperAid put in; the student acknowledges them


class SectionPlan(BaseModel):
    """One section of a chapter as the rulebook lays it out for this plan."""

    key: str
    number: str  # "1.2"
    heading: str
    brief: str
    words: int
    table: bool = False
    objective: str = ""  # the specific objective an empirical-review section covers
    # "objectives", "specific_objectives" or "questions": the approved statements are placed by code, word for word,
    # after the writer's introduction (`statements`; PAPER-AID: a model never rewords the student's statements).
    from_plan: str = ""
