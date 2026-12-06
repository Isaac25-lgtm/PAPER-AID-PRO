"""The research generator end to end, through the real API, with tasks run inline, the scholarly search replaced by
fixed registered works and a scripted model in place of DeepSeek. The scripted model misbehaves on purpose (an invented
population size, a passage that is not in the abstract, a typed citation, an unknown token) to prove that code, not the
model, decides what is delivered. No network, no key."""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.models import DocumentCitation, DocumentRevision, GenerationEvidence
from app.db.session import get_sessionmaker
from app.services.ai.providers import set_llm
from app.services.generator import pipeline
from app.services.scholarly.models import ScholarlyWork
from tests.conftest import ALICE, BOB

ABSTRACT_A = (
    "Among caregivers in Mukono District, malaria vaccine uptake was 45.5% and distance to the health facility was "
    "associated with lower completion of the schedule in rural parishes."
)
ABSTRACT_B = (
    "Health worker advice during antenatal visits was associated with higher vaccine acceptance among caregivers of "
    "children under two in central Uganda."
)
WORKS = [
    ScholarlyWork(
        title="Vaccine uptake and distance in Mukono", abstract=ABSTRACT_A, year=2023, doi="10.1000/uptake.a"
    ),
    ScholarlyWork(title="Health worker advice and acceptance", abstract=ABSTRACT_B, year=2024, doi="10.1000/advice.b"),
]
INPUTS = {
    "topic": "Malaria vaccine uptake among caregivers in Mukono District",
    "level": "MASTERS",
    "programme": "Master of Public Health",
    "study_area": "Mukono District",
    "population": "Caregivers of children under two",
    "study_type": "QUANTITATIVE",
    "population_size": 2400,
    "population_source": "District health office register, 2026",
}


def _data(prompt: str) -> dict:
    return json.loads(prompt.split("<paper_data>\n", 1)[1].rsplit("\n</paper_data>", 1)[0])


class GeneratorLLM:
    """Answers each step by its response schema."""

    model = "fake-deepseek"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.revised: list[str] = []

    async def generate_text(self, *, system, prompt, max_tokens):  # pragma: no cover - not used
        raise AssertionError("not expected")

    async def generate_json(self, *, system, prompt, schema, max_tokens):
        name = schema.__name__
        self.calls.append(name)
        data = _data(prompt)
        return schema.model_validate(getattr(self, name.lstrip("_").lower())(data)), self.model

    def needs(self, data):
        return {
            "needs": [
                {
                    "id": "n1",
                    "need": "Uptake and distance",
                    "query": "malaria vaccine uptake distance",
                    "broader": "vaccine uptake",
                    "coveredBy": [],
                },
                {
                    "id": "n2",
                    "need": "Health worker advice",
                    "query": "health worker advice vaccine",
                    "broader": "vaccine advice",
                    "coveredBy": [],
                },
            ]
        }

    def findings(self, data):
        out = []
        for work in data["works"]:
            words = work["abstract"].split()
            out.append(
                {"work": work["id"], "statement": work["title"], "passage": " ".join(words[:14]), "scope": "Uganda"}
            )
        # A passage that is not the source's own words: must never become evidence.
        out.append(
            {
                "work": data["works"][0]["id"],
                "statement": "x",
                "passage": "uptake reached ninety nine per cent everywhere in the country",
                "scope": "",
            }
        )
        return {"findings": out}

    def proposalplan(self, data):
        ids = [e["id"] for e in data["evidence"]]
        return {
            "title": "Determinants of malaria vaccine uptake among caregivers in Mukono District",
            "problem": "Uptake of the malaria vaccine remains below target in Mukono District.",
            "purpose": "To establish the determinants of malaria vaccine uptake among caregivers in Mukono District.",
            "specific_objectives": [
                "To assess the relationship between distance and uptake",
                "To examine caregivers' attitudes towards the vaccine",
                "To determine the role of health workers in uptake",
            ],
            "questions_kind": "QUESTIONS",
            "research_questions": [
                "How is distance related to uptake?",
                "What attitudes do caregivers hold?",
                "What role do health workers play?",
            ],
            "primary_question": "What determines malaria vaccine uptake among caregivers in Mukono District?",
            "alternative_hypotheses": [],
            "study_type": "QUANTITATIVE",
            "design": "A cross-sectional survey, because it measures uptake and its determinants at one time.",
            "study_area": "Mukono District",
            "population": "Caregivers of children under two",
            "sampling": "Multi-stage cluster sampling.",
            # The model invents a population size: code must replace it with the student's own figure.
            "sample_size": {
                "method": "YAMANE",
                "population": 99999,
                "population_source": "invented",
                "margin": 0.05,
                "confidence": 95,
                "proportion": 0.5,
                "stated": None,
                "rationale": "",
                "design_effect": None,
                "nonresponse_rate": None,
                "adjustment_source": "",
            },
            "inclusion": "Caregivers resident for six months.",
            "variables": {
                "independent": ["distance", "attitudes", "health worker advice"],
                "dependent": ["uptake"],
                "intervening": [],
            },
            "alignment": [
                {"objective": i, "data": "d", "collection": "Questionnaire", "analysis": "Logistic regression"}
                for i in (1, 2, 3)
            ],
            "theory": "The Health Belief Model.",
            "scope": "Mukono District, 2026.",
            "timeline_months": 6,
            "research_gap": {
                "known": "Uptake is low.",
                "missing": "Determinants in Mukono.",
                "contribution": "The objectives answer it.",
                "evidence": [*ids[:1], "Edeadbe"],
            },
            "gaps": [],
            "questions_for_student": [],
            "sampling_assumed": [],
        }

    def critique(self, data):
        return {"items": [], "overall": "Sound."}

    def planreview(self, data):
        return {"approved": True, "issues": []}

    def briefs(self, data):
        first = data["evidence"][0]["id"]
        return {
            "sections": [
                {"key": s["key"], "points": ["Make the point."], "evidence": [first, "Efffff0"]}
                for s in data["sections"]
            ]
        }

    def sections(self, data):
        out = []
        for s in data["sections"]:
            evidence = s["evidence"][0]["id"]
            if s.get("issues"):  # a repair or the student's request: a clean, traceable version
                text = f"REVISED {s['key']}: distance is associated with lower completion ⟦{evidence}⟧."
                if any("REQUEST" in i for i in s["issues"]):
                    self.revised.append(s["key"])
                out.append({"key": s["key"], "paragraphs": [text], "table": None})
                continue
            if s["key"] == "background":  # a typed citation and an unknown token: code must send it back
                text = f"Uptake was 45.5% ⟦{evidence}⟧ (Smith, 2020) and rising ⟦Eabcdef⟧."
            else:
                text = f"Distance is associated with lower completion ⟦{evidence}⟧."
            table = (
                {"caption": "Table 1: Work plan", "rows": [["Activity", "Month 1"], ["Data collection", "X"]]}
                if s["table"]
                else None
            )
            out.append({"key": s["key"], "paragraphs": [text], "table": table})
        return {"sections": out}

    def verdicts(self, data):  # the support check: every cited sentence here is the abstract's own claim
        return {"verdicts": [{"index": s["index"], "supported": True} for s in data["statements"]]}

    def grades(self, data):
        return {
            "sections": [
                {"key": s["key"], "grade": "REPAIR" if s["problems"] else "PASS", "issues": s["problems"], "note": ""}
                for s in data["sections"]
            ]
        }


@pytest.fixture
def scripted(monkeypatch):
    async def search(query: str, subject: str):
        return list(WORKS), [], 1

    monkeypatch.setattr(pipeline, "_search", search)
    llm = GeneratorLLM()
    set_llm(llm)
    yield llm
    set_llm(None)


async def _project(client, headers=ALICE) -> dict:
    response = await client.post(
        "/api/v1/generator/projects",
        json={"inputs": INPUTS, "title_page": {"student_name": "Grace N."}},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _run(client, project_id: str, body: dict, headers=ALICE) -> dict:
    response = await client.post(f"/api/v1/generator/projects/{project_id}/jobs", json=body, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


async def test_a_masters_proposal_from_plan_to_chapter_with_real_citations(client, scripted):
    status = (await client.get("/api/v1/generator/status", headers=ALICE)).json()
    assert status["ai"] is True and {lvl["key"] for lvl in status["guide"]["levels"]} == {
        "BACHELORS",
        "PGD",
        "MASTERS",
        "PHD",
    }

    project = await _project(client)
    job = await _run(client, project["id"], {"kind": "plan"})
    assert job["status"] == "succeeded", job
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    plan = view["plan"]
    assert view["plan_status"] == "draft" and view["problems"] == []
    assert plan["sample_size"]["population"] == 2400  # the student's figure, never the model's 99999
    assert plan["sample_size"]["population_source"] == INPUTS["population_source"]
    assert view["sample"]["size"] == 343  # Yamane from the student's N, by code
    async with get_sessionmaker()() as db:
        evidence = (await db.execute(select(GenerationEvidence))).scalars().all()
    assert evidence and all("ninety nine" not in e.passage for e in evidence)  # not the source's words: dropped
    assert all(e.paper_id for e in evidence)  # every piece of evidence is a catalogued, citable paper
    assert plan["research_gap"]["evidence"] and "Edeadbe" not in plan["research_gap"]["evidence"]

    # Chapters only from an approved plan.
    early = await client.post(
        f"/api/v1/generator/projects/{project['id']}/jobs", json={"kind": "chapter", "chapter": 1}, headers=ALICE
    )
    assert early.status_code == 409 and early.json()["error"]["code"] == "PLAN_NOT_APPROVED"
    approved = await client.post(
        f"/api/v1/generator/projects/{project['id']}/plan/approve",
        json={"base_version": view["plan_version"], "acknowledged": True},
        headers=ALICE,
    )
    assert approved.status_code == 200 and approved.json()["plan_status"] == "approved"

    job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert job["status"] == "succeeded", job
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    chapter = view["chapters"][0]
    assert chapter["written"] and chapter["document_id"]
    doc = (await client.get(f"/api/v1/documents/{chapter['document_id']}", headers=ALICE)).json()
    text = json.dumps(doc["content"])
    assert "Chapter One: General Introduction" in text and "1.1 Background to the Study" in text
    assert "⟦" not in text and "(Smith, 2020)" not in text  # no token or typed citation survives
    assert "REVISED background" in text  # the section with code problems was repaired
    # The student's approved objectives and questions are placed word for word.
    for statement in [
        *plan["specific_objectives"],
        *plan["research_questions"],
        plan["purpose"],
        plan["primary_question"],
    ]:
        assert statement in text
    citations = re.findall(r'"citationIds": \[([^\]]*)\]', text)
    assert citations
    async with get_sessionmaker()() as db:
        records = (
            (await db.execute(select(DocumentCitation).where(DocumentCitation.document_id == chapter["document_id"])))
            .scalars()
            .all()
        )
    assert records and {r.paper_id for r in records} <= {e.paper_id for e in evidence}
    rendered = await client.get(f"/api/v1/documents/{chapter['document_id']}/rendered-citations", headers=ALICE)
    assert rendered.status_code == 200 and rendered.json()["bibliography"]  # a real reference list


async def test_ask_for_changes_revises_only_the_named_section_and_keeps_history(client, scripted):
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    await client.post(
        f"/api/v1/generator/projects/{project['id']}/plan/approve",
        json={"base_version": view["plan_version"], "acknowledged": True},
        headers=ALICE,
    )
    await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    document_id = view["chapters"][0]["document_id"]

    job = await _run(
        client,
        project["id"],
        {"kind": "revise", "chapter": 1, "request": "REQUEST: make 1.6 Justification of the Study shorter."},
    )
    assert job["status"] == "succeeded", job
    assert scripted.revised == ["justification"]  # only the section the request names
    doc = (await client.get(f"/api/v1/documents/{document_id}", headers=ALICE)).json()
    assert "REVISED justification" in json.dumps(doc["content"])
    async with get_sessionmaker()() as db:
        versions = (
            (await db.execute(select(DocumentRevision).where(DocumentRevision.document_id == document_id)))
            .scalars()
            .all()
        )
    assert len(versions) >= 3  # created, generated, revised: the earlier text stays in the history


async def test_editing_an_approved_plan_flags_the_sections_built_on_the_change(client, scripted):
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    await client.post(
        f"/api/v1/generator/projects/{project['id']}/plan/approve",
        json={"base_version": view["plan_version"], "acknowledged": True},
        headers=ALICE,
    )
    await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    view = (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).json()
    plan = view["plan"]
    plan["scope"] = "Mukono District, 2027, determinants of uptake."
    edited = await client.put(
        f"/api/v1/generator/projects/{project['id']}/plan",
        json={"plan": plan, "base_version": view["plan_version"]},
        headers=ALICE,
    )
    assert edited.status_code == 200
    after = edited.json()
    assert after["plan_status"] == "draft"  # approve again before writing more
    assert after["chapters"][0]["needs_review"] == ["1.5 Scope of the Study"]
    stale = await client.put(
        f"/api/v1/generator/projects/{project['id']}/plan",
        json={"plan": plan, "base_version": view["plan_version"]},
        headers=ALICE,
    )
    assert stale.status_code == 409  # an edit based on an old version is refused


async def test_without_ai_or_outside_the_cohort_writing_steps_are_refused_and_nothing_is_invented(client, monkeypatch):
    set_llm(None)
    project = await _project(client)
    off = await client.post(f"/api/v1/generator/projects/{project['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert off.status_code == 503 and off.json()["error"]["code"] == "AI_NOT_CONFIGURED"
    assert (await client.get("/api/v1/generator/status", headers=ALICE)).json()["ai"] is False
    # Projects and the sample-size calculator work without AI.
    sample = await client.post(
        f"/api/v1/generator/projects/{project['id']}/sample-size",
        json={"sample_size": {"method": "KREJCIE_MORGAN", "population": 2400}},
        headers=ALICE,
    )
    assert sample.json()["size"] is None and "comes from" in sample.json()["missing"]  # a figure needs its source
    sample = await client.post(
        f"/api/v1/generator/projects/{project['id']}/sample-size",
        json={"sample_size": {"method": "KREJCIE_MORGAN", "population": 2400, "population_source": "Register, 2026"}},
        headers=ALICE,
    )
    assert sample.json()["size"] == 332
    set_llm(GeneratorLLM())
    try:
        monkeypatch.setattr(get_settings(), "ai_access", "pilot")
        monkeypatch.setattr(get_settings(), "ai_pilot_emails", "someone@example.edu")
        outside = await client.post(
            f"/api/v1/generator/projects/{project['id']}/jobs", json={"kind": "plan"}, headers=ALICE
        )
        assert outside.status_code == 403 and outside.json()["error"]["code"] == "AI_NOT_ENABLED_FOR_ACCOUNT"
    finally:
        set_llm(None)


async def test_a_proposal_is_private_to_its_owner_and_in_their_data_export(client, scripted):
    project = await _project(client)
    assert (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=BOB)).status_code == 404
    assert (
        await client.post(f"/api/v1/generator/projects/{project['id']}/jobs", json={"kind": "plan"}, headers=BOB)
    ).status_code == 404
    assert [p["id"] for p in (await client.get("/api/v1/generator/projects", headers=BOB)).json()] == []
    await _run(client, project["id"], {"kind": "plan"})
    export = await client.get("/api/v1/me/export", headers=ALICE)
    assert export.status_code == 200
    import io
    import zipfile

    names = zipfile.ZipFile(io.BytesIO(export.content)).namelist()
    assert f"proposals/{project['id']}.json" in names
    assert (await client.delete(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).status_code == 204
    assert (await client.get(f"/api/v1/generator/projects/{project['id']}", headers=ALICE)).status_code == 404
