"""Regression tests for the Codex audit of the research generator (docs/PAPERAID_V2_RESEARCH_GENERATOR_AUDIT.md),
one or more per finding, through the real API with tasks run inline and the scripted model of test_generator_api."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.config import get_settings
from app.db.models import Document, GenerationEvidence, GenerationJob, ResearchProject, User
from app.db.session import get_engine, get_sessionmaker
from app.services.ai.providers import set_llm
from app.services.generator import jobs, pipeline, statements
from app.services.generator.models import ProposalPlan
from tests.conftest import ALICE
from tests.test_generator_api import INPUTS, GeneratorLLM, _project, _run
from tests.test_generator_api import scripted as scripted

BASE = "/api/v1/generator/projects"


async def _approved(client, project_id: str) -> dict:
    await _run(client, project_id, {"kind": "plan"})
    view = (await client.get(f"{BASE}/{project_id}", headers=ALICE)).json()
    approved = await client.post(
        f"{BASE}/{project_id}/plan/approve",
        json={"base_version": view["plan_version"], "acknowledged": True},
        headers=ALICE,
    )
    assert approved.status_code == 200, approved.text
    return approved.json()


async def _job(job_id: str) -> GenerationJob:
    async with get_sessionmaker()() as db:
        job = await db.get(GenerationJob, uuid.UUID(job_id))
        assert job is not None
        return job


async def _alice_documents() -> list[Document]:
    async with get_sessionmaker()() as db:
        alice = (await db.execute(select(User).where(User.email == "alice@example.edu"))).scalar_one()
        return list((await db.execute(select(Document).where(Document.user_id == alice.id))).scalars())


class Hooked(GeneratorLLM):
    """The scripted model, with something happening while a chapter is being written."""

    def __init__(self, during_writing) -> None:
        super().__init__()
        self.during_writing = during_writing
        self.prompts: list[str] = []
        self.fired = False

    async def generate_json(self, *, system, prompt, schema, max_tokens):
        self.prompts.append(prompt)
        if schema.__name__ == "_Sections" and not self.fired:
            self.fired = True
            await self.during_writing()
        return await super().generate_json(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens)


# ------------------------------------------------------------------------------------------------ RG01, RG13
async def test_rg01_a_worker_that_lost_its_job_stores_nothing(client, scripted):
    project = await _project(client)
    await _approved(client, project["id"])
    before = len(await _alice_documents())

    async def taken_over() -> None:  # another delivery claimed the job meanwhile (a new attempt token)
        async with get_sessionmaker()() as db:
            await db.execute(update(GenerationJob).values(attempt_token=uuid.uuid4()))
            await db.commit()

    set_llm(Hooked(taken_over))
    job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert job["status"] == "running"  # left to its new owner, never closed or published by the old one
    assert len(await _alice_documents()) == before
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    assert view["chapters"][0]["written"] is False


async def test_rg13_a_chapter_is_never_published_from_a_plan_changed_meanwhile(client, scripted):
    project = await _project(client)
    await _approved(client, project["id"])

    async def plan_changed() -> None:
        async with get_sessionmaker()() as db:
            await db.execute(
                update(ResearchProject).values(plan_version=ResearchProject.plan_version + 1, plan_status="draft")
            )
            await db.commit()

    set_llm(Hooked(plan_changed))
    job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert job["status"] == "failed" and "changed the plan" in job["error"]
    assert not any("Chapter One" in d.title for d in await _alice_documents())


# ---------------------------------------------------------------------------------------------------- RG03
async def test_rg03_a_chapter_the_student_edited_is_never_overwritten(client, scripted):
    project = await _project(client)
    await _approved(client, project["id"])
    await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    original = view["chapters"][0]["document_id"]
    doc = (await client.get(f"/api/v1/documents/{original}", headers=ALICE)).json()
    mine = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "MY OWN WORDS"}]}]}
    saved = await client.patch(
        f"/api/v1/documents/{original}", json={"content": mine, "base_version": doc["version"]}, headers=ALICE
    )
    assert saved.status_code == 200, saved.text

    job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert job["status"] == "succeeded" and job["result"]["separate_copy"] is True
    assert job["result"]["document_id"] != original and "separate document" in job["warnings"][0]
    kept = (await client.get(f"/api/v1/documents/{original}", headers=ALICE)).json()
    assert "MY OWN WORDS" in json.dumps(kept["content"])  # the student's chapter is untouched
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    assert view["chapters"][0]["document_id"] == original


# ---------------------------------------------------------------------------------------------------- RG02
async def test_rg02_a_job_whose_worker_died_is_recovered_or_closed(client, scripted):
    project = await _project(client)
    async with get_sessionmaker()() as db:
        row = await db.get(ResearchProject, uuid.UUID(project["id"]))
        assert row is not None
        stuck = GenerationJob(
            project_id=row.id,
            user_id=row.user_id,
            kind="plan",
            request="",
            status="running",
            attempts=1,
            attempt_token=uuid.uuid4(),
            lease_expires_at=datetime.now(UTC) - timedelta(minutes=1),
            base_plan_version=0,
            usage={},
            result={},
        )
        db.add(stuck)
        await db.commit()
        stuck_id = stuck.id
    async with get_sessionmaker()() as db:
        assert await jobs.recover_generation_jobs(db) == 1
    recovered = await _job(str(stuck_id))
    assert recovered.status == "succeeded" and recovered.attempts == 2  # re-dispatched and run again

    async with get_sessionmaker()() as db:
        spent = GenerationJob(
            project_id=uuid.UUID(project["id"]),
            user_id=recovered.user_id,
            kind="plan",
            request="",
            status="running",
            attempts=jobs.MAX_ATTEMPTS,
            attempt_token=uuid.uuid4(),
            lease_expires_at=datetime.now(UTC) - timedelta(minutes=1),
            base_plan_version=1,
            usage={},
            result={},
        )
        db.add(spent)
        await db.commit()
        spent_id = spent.id
    async with get_sessionmaker()() as db:
        await jobs.recover_generation_jobs(db)
    closed = await _job(str(spent_id))
    assert closed.status == "failed" and closed.error == jobs.EXPIRED and closed.attempt_token is None


# ---------------------------------------------------------------------------------------------------- RG09
async def test_rg09_a_step_stops_at_its_ceiling_of_ai_requests_and_records_usage(client, scripted, monkeypatch):
    monkeypatch.setitem(jobs.MAX_CALLS, "plan", 2)
    project = await _project(client)
    job = await _run(client, project["id"], {"kind": "plan"})
    assert job["status"] == "failed" and "limit of AI requests" in job["error"]
    stored = await _job(job["id"])
    assert stored.usage["calls"] == 2
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    assert view["plan"] is None  # nothing half-made is kept


# ---------------------------------------------------------------------------------------------------- RG07
async def test_rg07_a_step_stops_when_the_account_may_no_longer_use_ai(client, scripted):
    project = await _project(client)
    await _approved(client, project["id"])

    async def deactivated() -> None:
        async with get_sessionmaker()() as db:
            await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=False))
            await db.commit()

    set_llm(Hooked(deactivated))
    try:
        job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    finally:
        async with get_sessionmaker()() as db:
            await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=True))
            await db.commit()
    assert job["status"] == "failed" and job["error"] == jobs.NO_ACCESS


# ----------------------------------------------------------------------------------------------- RG04, RG25
async def test_rg04_one_step_per_student_and_a_deployment_wide_cap(client, scripted, monkeypatch):
    first = await _project(client)
    second = await _project(client)
    async with get_sessionmaker()() as db:
        row = await db.get(ResearchProject, uuid.UUID(first["id"]))
        assert row is not None
        db.add(GenerationJob(project_id=row.id, user_id=row.user_id, kind="plan", request="", status="queued",
                             usage={}, result={}))  # fmt: skip
        await db.commit()
    busy = await client.post(f"{BASE}/{second['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "STEP_RUNNING"
    async with get_sessionmaker()() as db:
        await db.execute(update(GenerationJob).values(status="failed"))
        await db.commit()
    monkeypatch.setattr(get_settings(), "generation_max_active", 0)
    capped = await client.post(f"{BASE}/{second['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert capped.status_code == 429


async def test_rg04_rg25_writing_is_off_by_switch_and_without_the_generators_own_queue(client, scripted, monkeypatch):
    project = await _project(client)
    monkeypatch.setattr(get_settings(), "generator_enabled", False)
    off = await client.post(f"{BASE}/{project['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert off.status_code == 503 and off.json()["error"]["code"] == "AI_FEATURE_OFF"
    status = (await client.get("/api/v1/generator/status", headers=ALICE)).json()
    assert status["ai"] is False and status["enabled"] is False
    monkeypatch.setattr(get_settings(), "generator_enabled", True)
    monkeypatch.setattr(get_settings(), "tasks_backend", "cloud_tasks")
    monkeypatch.setattr(get_settings(), "tasks_generation_queue", "")
    shared = await client.post(f"{BASE}/{project['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert shared.status_code == 503  # never on paper processing's queue


# ------------------------------------------------------------------------------------------------ RG16, RG19
async def test_rg16_rg19_plan_edits_keep_the_students_figures_and_wait_for_a_running_step(client, scripted):
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    plan = view["plan"]
    assert plan["sampling_assumed"]  # the margin of error PaperAid assumed is shown for confirmation
    unconfirmed = await client.post(
        f"{BASE}/{project['id']}/plan/approve", json={"base_version": view["plan_version"]}, headers=ALICE
    )
    assert unconfirmed.status_code == 422 and unconfirmed.json()["error"]["details"]["assumed"]

    plan["sample_size"]["population"] = 5000
    plan["sample_size"]["population_source"] = ""
    sourceless = await client.put(
        f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": view["plan_version"]}, headers=ALICE
    )
    assert sourceless.status_code == 422
    plan["sample_size"]["population"] = None
    cleared = await client.put(
        f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": view["plan_version"]}, headers=ALICE
    )
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["inputs"]["population_size"] is None and body["inputs"]["population_source"] == ""  # cleared too

    async with get_sessionmaker()() as db:
        row = await db.get(ResearchProject, uuid.UUID(project["id"]))
        assert row is not None
        db.add(GenerationJob(project_id=row.id, user_id=row.user_id, kind="plan", request="", status="running",
                             usage={}, result={}))  # fmt: skip
        await db.commit()
    blocked = await client.put(
        f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": body["plan_version"]}, headers=ALICE
    )
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "STEP_RUNNING"


# ------------------------------------------------------------------------------------------- RG07, RG21, RG17
async def test_rg21_the_title_page_is_printed_but_never_sent_to_a_model(client, scripted):
    response = await client.post(
        BASE,
        json={
            "inputs": INPUTS,
            "title_page": {"student_name": "Grace Nakato", "reg_number": "2026/MPH/0042", "institution": "UCU"},
        },
        headers=ALICE,
    )
    project = response.json()
    assert project["guide_label"] and "APA" in project["citation_note"]
    llm = Hooked(_nothing)
    set_llm(llm)
    await _approved(client, project["id"])
    await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert llm.prompts and not any("Grace Nakato" in p or "2026/MPH/0042" in p for p in llm.prompts)
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    doc = (await client.get(f"/api/v1/documents/{view['chapters'][0]['document_id']}", headers=ALICE)).json()
    text = json.dumps(doc["content"])
    assert "By Grace Nakato" in text and "Registration number: 2026/MPH/0042" in text
    assert pipeline.AI_NOTE in text  # the chapter says it was drafted with AI (RG07)
    assert get_engine().sync_engine.hide_parameters is True  # statement parameters never reach logs


async def _nothing() -> None:
    return None


# ---------------------------------------------------------------------------------------------- RG12, RG20
async def test_rg12_rg20_evidence_identity_and_a_complete_export(client, scripted):
    project = await _project(client)
    await _approved(client, project["id"])
    await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    async with get_sessionmaker()() as db:
        evidence = (await db.execute(select(GenerationEvidence))).scalars().all()
    assert len({e.identity for e in evidence}) == len(evidence)  # the same passage is stored once
    export = await client.get("/api/v1/me/export", headers=ALICE)
    archive = zipfile.ZipFile(io.BytesIO(export.content))
    data = json.loads(archive.read(f"proposals/{project['id']}.json"))
    assert "document_id" not in data and data["chapters"]["1"]["sections"]
    assert all({"paper_id", "identity", "chapter"} <= set(e) for e in data["evidence"])
    assert all(step["usage"].get("calls") for step in data["steps"]) and data["steps"][-1]["result"]["document_id"]


# ---------------------------------------------------------------------------------------------------- RG15
@pytest.mark.parametrize("descriptive_first", [True, False])
def test_rg15_hypotheses_are_paired_by_null_hypothesis_never_by_position(descriptive_first):
    descriptive = "What attitudes do caregivers hold towards the vaccine?"
    nulls = ["H01: Distance is not associated with uptake.", "H02: Advice is not associated with uptake."]
    questions = [descriptive, *nulls] if descriptive_first else [*nulls, descriptive]
    plan = ProposalPlan(
        title="T",
        problem="P",
        purpose="To establish the determinants of uptake.",
        specific_objectives=["To assess distance", "To describe attitudes", "To examine advice"],
        questions_kind="HYPOTHESES",
        research_questions=questions,
        alternative_hypotheses=["HA1: Distance is associated with uptake.", "HA2: Advice is associated with uptake."],
        study_type="QUANTITATIVE",
        design="Cross-sectional.",
        scope="S",
    )
    placed = {b.heading: b.items for b in statements.blocks(plan, "questions")}
    assert placed["Research Questions"] == [descriptive]
    assert placed["Research Hypotheses"] == [
        "H01: Distance is not associated with uptake.",
        "HA1: Distance is associated with uptake.",
        "H02: Advice is not associated with uptake.",
        "HA2: Advice is associated with uptake.",
    ]
    assert statements.introduction(["To assess distance and uptake, the study asks:", "1) What attitudes?"], plan) == [
        "To assess distance and uptake, the study asks:"
    ]


# ---------------------------------------------------------------------------------------------------- RG22
async def test_rg22_every_retained_foreign_key_lookup_is_indexed_and_the_unused_link_is_gone(client):
    from sqlalchemy import text

    async with get_sessionmaker()() as db:
        indexes = (
            await db.execute(text("select tablename, indexdef from pg_indexes where schemaname = 'public'"))
        ).all()
        columns = {
            (row[0], col) for row in (await db.execute(text(
                "select table_name, column_name from information_schema.columns where table_schema = 'public'"
            ))).all() for col in [row[1]]
        }  # fmt: skip

    def indexed(table: str, column: str) -> bool:
        return any(t == table and f"({column}" in d for t, d in indexes)

    assert indexed("generation_jobs", "user_id")  # account deletion
    assert indexed("generation_evidence", "paper_id")  # paper deletion (SET NULL)
    assert indexed("generation_jobs", "project_id") and indexed("assistant_messages", "conversation_id")
    assert ("research_projects", "document_id") not in columns  # chapters are linked through `sections` only


# ---------------------------------------------------------------------------------------------------- RG07
def test_rg07_searches_never_carry_the_students_private_words():
    from app.services.generator.models import ProposalInputs

    snap = pipeline.Snapshot(
        project_id=uuid.uuid4(),
        rulebook_id="ucu-2018-v2",
        title="t",
        inputs=ProposalInputs(
            topic="Mobile money use among small traders in Gulu",
            level="MASTERS",
            notes="My supervisor Dr Okelloworth wants the Bweyogerere pilot data from 2025 kept confidential.",
        ),
        plan=None,
        plan_version=0,
        plan_status="none",
        sections={},
        title_page={"student_name": "Grace Nakato", "reg_number": "2026/MBA/0042"},
    )
    private = pipeline.private_words(snap, None)
    query = pipeline.public_query(
        "mobile money traders Gulu Okelloworth Bweyogerere grace.n@uni.ac.ug 2026/MBA/0042 https://x.y 2025", private
    )
    assert query == "mobile money traders Gulu 2025"
