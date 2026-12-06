"""The research generator's rules, by code only: the standard guide (PAPER-AID's UCU 2018 v2 rulebook), the level
rules, word targets, sample sizes and decision tracking. Several assertions are PAPER-AID's own tests
(`tests/test_proposals.py`), kept to prove the port gives the same answers."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.generator import decisions, rulebook, sampling
from app.services.generator.models import ProposalPlan, SampleSize

STANDARD = rulebook.DEFAULT

PLAN = {
    "title": "Determinants of malaria vaccine uptake among caregivers in Mukono District",
    "problem": "Uptake of the malaria vaccine remains below target, and the reasons in Mukono are not known.",
    "purpose": "To establish the determinants of malaria vaccine uptake among caregivers in Mukono District.",
    "specific_objectives": [
        "To assess the effect of distance on uptake",
        "To examine caregivers' attitudes towards the vaccine",
        "To determine the role of health workers in uptake",
    ],
    "questions_kind": "QUESTIONS",
    "research_questions": [
        "How does distance affect uptake?",
        "What attitudes do caregivers hold?",
        "What role do health workers play?",
    ],
    "primary_question": "What determines malaria vaccine uptake among caregivers in Mukono District?",
    "alternative_hypotheses": [],
    "study_type": "QUANTITATIVE",
    "design": "A cross-sectional survey, because it measures uptake and its determinants at one time.",
    "study_area": "Mukono District",
    "population": "Caregivers of children under two",
    "sampling": "Multi-stage cluster sampling of parishes and households.",
    "sample_size": {
        "method": "YAMANE",
        "population": 2400,
        "population_source": "District register, 2026",  # a population figure needs its source (audit RG16)
        "margin": 0.05,
        "confidence": 95,
        "proportion": 0.5,
    },
    "inclusion": "Caregivers of children aged 6-23 months living in the district for six months.",
    "variables": {"independent": ["distance", "attitudes", "health worker advice"], "dependent": ["vaccine uptake"]},
    "alignment": [
        {"objective": 1, "data": "Distance and uptake", "collection": "Questionnaire", "analysis": "Chi-square test"},
        {"objective": 2, "data": "Attitude scores", "collection": "Questionnaire", "analysis": "Regression"},
        {"objective": 3, "data": "Advice received", "collection": "Questionnaire", "analysis": "Logistic regression"},
    ],
    "theory": "The Health Belief Model, because uptake depends on perceived barriers and cues to action.",
    "scope": "Mukono District, 2026, determinants of uptake.",
    "timeline_months": 6,
}


def plan(**changes: object) -> ProposalPlan:
    return ProposalPlan.model_validate({**PLAN, **changes})


def test_the_rulebook_is_paper_aids_file_byte_for_byte():
    path = Path(rulebook.RULEBOOKS) / f"{STANDARD}.json"
    # Line endings normalised: git stores LF; a Windows checkout may hold CRLF. This is the hash of PAPER-AID's
    # committed backend/app/proposals/rulebooks/ucu-2018-v2.json.
    normalised = path.read_bytes().replace(bytes([13, 10]), bytes([10]))  # CRLF -> LF
    assert hashlib.sha256(normalised).hexdigest() == "e7f7203beb6500ab914cd359d4a5c8308af0cdcfd28944ad67de9a96e89242c1"
    book = rulebook.load(STANDARD)
    assert book["institution"] == "Uganda Christian University" and book["words_per_page"] == 250


def test_levels_their_page_bands_and_proposal_lengths():
    assert {level["key"]: level["pages"] for level in rulebook.summary()["levels"]} == {
        "BACHELORS": [10, 20],
        "PGD": [15, 30],
        "MASTERS": [15, 30],
        "PHD": [25, 45],
    }
    # The middle of the band at 250 words a page.
    assert rulebook.target_words(STANDARD, "BACHELORS") == 15 * 250
    assert rulebook.target_words(STANDARD, "MASTERS") == 22 * 250
    assert rulebook.target_words(STANDARD, "PHD") == 35 * 250


def test_three_objectives_for_bachelors_pgd_and_masters_four_on_request_and_phd_follows_the_guide():
    for level in ("BACHELORS", "PGD", "MASTERS"):
        assert rulebook.objective_range(STANDARD, level) == (2, 3)
        assert rulebook.objective_range(STANDARD, level, four=True) == (2, 4)
    assert rulebook.objective_range(STANDARD, "PHD") == (2, 5)
    four = plan(
        specific_objectives=[*PLAN["specific_objectives"], "To describe uptake by age"],  # type: ignore[list-item]
        research_questions=[*PLAN["research_questions"], "How does uptake vary by age?"],  # type: ignore[list-item]
        alignment=[*PLAN["alignment"], {"objective": 4, "data": "d", "collection": "c", "analysis": "a"}],  # type: ignore[list-item]
    )
    assert any("takes 2 to 3 specific objectives" in p for p in rulebook.plan_problems(STANDARD, four, "MASTERS"))
    assert rulebook.plan_problems(STANDARD, four, "MASTERS", four=True) == []
    assert rulebook.plan_problems(STANDARD, four, "PHD") == []


def test_sections_follow_the_manual_and_the_study_type():  # PAPER-AID's test, on the v2 guide
    quantitative = rulebook.sections(STANDARD, 3, "MASTERS", plan())
    qualitative = rulebook.sections(STANDARD, 3, "MASTERS", plan(study_type="QUALITATIVE"))
    assert "variables" in {s.key for s in quantitative} and "variables" not in {s.key for s in qualitative}
    review = rulebook.sections(STANDARD, 2, "MASTERS", plan())
    assert [s.key for s in review if s.key.startswith("empirical")] == ["empirical1", "empirical2", "empirical3"]
    assert review[2].heading == "The effect of distance on uptake"  # PAPER-AID's own expectation
    assert [s.number for s in review][:2] == ["2.0", "2.1"]
    workplan = next(s for s in quantitative if s.key == "workplan")
    assert workplan.table


def test_objectives_and_questions_are_placed_from_the_plan_and_hypotheses_rename_the_section():
    chapter_one = {s.key: s for s in rulebook.sections(STANDARD, 1, "MASTERS", plan())}
    assert chapter_one["objectives"].from_plan == "objectives" and chapter_one["questions"].from_plan == "questions"
    assert chapter_one["background"].from_plan == ""
    with_hypotheses = {s.key: s for s in rulebook.sections(STANDARD, 1, "MASTERS", plan(questions_kind="HYPOTHESES"))}
    assert with_hypotheses["questions"].heading == "Research Hypotheses"


def test_word_targets_add_up_to_the_chapter_share():
    level = "MASTERS"
    total = rulebook.target_words(STANDARD, level)
    for number, share in ((1, 0.35), (2, 0.40), (3, 0.25)):
        words = sum(s.words for s in rulebook.sections(STANDARD, number, level, plan()))
        assert abs(words - total * share) <= total * share * 0.12, (number, words)


def test_plan_rules_block_structure_and_hypotheses_need_their_pairs():
    assert rulebook.plan_problems(STANDARD, plan(), "MASTERS") == []
    uneven = plan(research_questions=["Only one?"])
    assert any("own research question" in p for p in rulebook.plan_problems(STANDARD, uneven))
    no_row = plan(alignment=PLAN["alignment"][:2])  # type: ignore[index]
    assert any("Objective 3" in p for p in rulebook.plan_problems(STANDARD, no_row))
    assert any("primary research question" in p for p in rulebook.plan_problems(STANDARD, plan(primary_question="")))
    nulls = ["H01: Distance is not associated with uptake.", "H02: Attitudes are not associated with uptake."]
    hypotheses = plan(
        questions_kind="HYPOTHESES",
        research_questions=[*nulls, "What role do health workers play?"],  # a descriptive objective stays a question
        alternative_hypotheses=["Ha1: Distance is associated with uptake."],
    )
    assert any("2 null hypotheses, 1 alternatives" in p for p in rulebook.plan_problems(STANDARD, hypotheses))
    paired = hypotheses.model_copy(update={"alternative_hypotheses": ["Ha1: ...", "Ha2: ..."]})
    assert rulebook.plan_problems(STANDARD, paired) == []
    qualitative = plan(study_type="QUALITATIVE", questions_kind="HYPOTHESES", alternative_hypotheses=["a", "b", "c"])
    assert any("statistical testing" in p for p in rulebook.plan_problems(STANDARD, qualitative))


def test_past_tense_questions_are_advised_against():
    assert rulebook.past_tense("What factors influenced uptake in 2024?")
    assert not rulebook.past_tense("What factors are associated with uptake?")
    advice = rulebook.plan_advice(STANDARD, plan(research_questions=["How did distance affect uptake?", "b", "c"]))
    assert advice and "past tense" in advice[0]


def test_sample_sizes_are_calculated_by_code_from_the_students_figures():  # PAPER-AID's figures exactly
    assert sampling.calculate(SampleSize(method="YAMANE", population=2400)).size == 343
    assert sampling.calculate(SampleSize(method="KREJCIE_MORGAN", population=2400)).size == 332
    assert sampling.calculate(SampleSize(method="COCHRAN")).size == 385
    assert sampling.calculate(SampleSize(method="COCHRAN", population=2400)).size == 332
    missing = sampling.calculate(SampleSize(method="YAMANE"))
    assert missing.size is None and "accessible population" in missing.missing
    assert rulebook.chapter_blockers(plan(sample_size={"method": "YAMANE"}), 3)
    assert rulebook.chapter_blockers(plan(sample_size={"method": "YAMANE"}), 1) == []
    assert rulebook.chapter_blockers(plan(sample_size={"method": "SATURATION", "stated": 20}), 3)
    qualitative = plan(study_type="QUALITATIVE", sample_size={"method": "SATURATION", "stated": 20})
    assert rulebook.chapter_blockers(qualitative, 3)  # a stated number needs its reason (audit RG16)
    qualitative = plan(
        study_type="QUALITATIVE",
        sample_size={"method": "SATURATION", "stated": 20, "rationale": "Saturation is usual at 15 to 25 interviews."},
    )
    assert rulebook.chapter_blockers(qualitative, 3) == []


def test_sampling_adjustments_need_a_source_and_never_exceed_the_population():
    base = {"method": "YAMANE", "population": 2400}
    assert "rationale or source" in sampling.calculate(SampleSize(**base, design_effect=1.5)).missing  # type: ignore[arg-type]
    adjusted = sampling.calculate(SampleSize(**base, design_effect=1.5, adjustment_source="pilot"))  # type: ignore[arg-type]
    assert adjusted.size == 515 and "not evidence of statistical power" in adjusted.steps
    too_many = SampleSize(method="YAMANE", population=400, design_effect=4, adjustment_source="pilot")
    assert "exceeds the stated accessible population" in sampling.calculate(too_many).missing


def test_changing_one_decision_flags_only_the_sections_built_on_it():  # PAPER-AID's test
    before = plan()
    sections = [
        ("2.1 Theoretical Review", decisions.stamp(2, "theory", before)),
        ("2.3 Attitudes", decisions.stamp(2, "empirical2", before)),
        ("2.2 Distance", decisions.stamp(2, "empirical1", before)),
    ]
    objectives = PLAN["specific_objectives"]
    after = plan(specific_objectives=[objectives[0], "To examine caregivers' trust in the vaccine", objectives[2]])  # type: ignore[index]
    assert decisions.stale(sections, before) == []
    assert decisions.stale(sections, after) == ["2.3 Attitudes"]
    assert "O2" in decisions.changed(before, after)
