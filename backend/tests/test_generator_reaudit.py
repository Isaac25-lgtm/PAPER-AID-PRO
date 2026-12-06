"""Regression tests for the system-wide re-audit (docs/PAPERAID_V2_RESEARCH_GENERATOR_SYSTEM_REAUDIT.md), one or more
per finding S01-S17, against real PostgreSQL with mocked providers. No network, no key."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import re
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
import respx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.db.models import (
    AssistantMessage,
    GenerationAdmission,
    GenerationEvidence,
    GenerationJob,
    Paper,
    PaperVisibility,
    ResearchProject,
    User,
)
from app.db.session import get_engine, get_sessionmaker
from app.errors import AIOutputInvalid, Conflict, UpstreamError
from app.services.ai import providers
from app.services.ai.providers import DeepSeekLLM, Meter, metering, set_llm
from app.services.assistant import clean_advice
from app.services.generator import checks, jobs, pipeline, publish
from app.services.generator.models import ProposalInputs, ProposalPlan
from app.services.privacy import Redaction
from app.services.scholarly.models import ScholarlyWork
from tests import conftest
from tests.conftest import ALICE
from tests.test_assistant import ChatLLM, _library_paper
from tests.test_generator_api import INPUTS, GeneratorLLM, _project, _run
from tests.test_generator_api import scripted as scripted

BASE = "/api/v1/generator/projects"
BACKEND = Path(__file__).resolve().parents[1]
COVER = {"student_name": "Grace Nakato", "reg_number": "2026/MPH/0042", "supervisor": "Dr Peter Okello"}


async def _alice() -> User:
    async with get_sessionmaker()() as db:
        return (await db.execute(select(User).where(User.email == "alice@example.edu"))).scalar_one()


# ---------------------------------------------------------------------------------------------------------- S01
class Recording:
    model = "recording"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate_text(self, *, system, prompt, max_tokens):
        self.prompts.append(prompt)
        return providers.LLMResult(text="Thanks to [private detail 1] for the guidance.", model=self.model)

    async def generate_json(self, *, system, prompt, schema, max_tokens):  # pragma: no cover - not used
        raise AssertionError("not expected")


async def test_s01_title_page_details_never_reach_the_editors_ai(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_autocomplete_enabled", True)
    created = await client.post(BASE, json={"inputs": INPUTS, "title_page": COVER}, headers=ALICE)
    assert created.status_code == 201
    doc = (await client.post("/api/v1/documents", json={"title": "Chapter One"}, headers=ALICE)).json()
    cover = "By Grace Nakato\nRegistration number: 2026/MPH/0042\nSupervisor: Dr Peter Okello\nThanks to Nakato."
    llm = Recording()
    set_llm(llm)
    try:
        done = await client.post(
            "/api/v1/ai/complete", json={"document_id": doc["id"], "preceding_text": cover}, headers=ALICE
        )
        rewritten = await client.post(
            "/api/v1/ai/rewrite", json={"text": cover, "mode": "concise", "context": cover}, headers=ALICE
        )
    finally:
        set_llm(None)
    assert done.status_code == 200 and rewritten.status_code == 200, (done.text, rewritten.text)
    sent = "\n".join(llm.prompts)
    for detail in ("Grace", "Nakato", "2026/MPH/0042", "Okello", "Peter"):
        assert detail not in sent
    assert "[private detail" in sent  # replaced, not silently dropped
    assert "Dr Peter Okello" in done.json()["text"] or "Grace Nakato" in done.json()["text"]  # restored for the student


def test_s01_redaction_is_whole_word_and_reversible():
    private = Redaction(["Grace Nakato", "Nakato", "2026/MPH/0042"])
    text = private.redact("Grace Nakato (2026/MPH/0042) met Nakatosha; nakato agreed.")
    assert not re.search(r"(?i)nakato", text) and "Nakatosha" in text and "0042" not in text
    assert private.restore(text).startswith("Grace Nakato (2026/MPH/0042)")


# ---------------------------------------------------------------------------------------------------------- S02
async def test_s02_concurrent_admissions_are_decided_one_after_another(client):
    from app.api.routes.generator import _admit

    first, second = await _project(client), await _project(client)
    alice = await _alice()
    settings = get_settings()
    async with get_sessionmaker()() as a, get_sessionmaker()() as b:
        await _admit(a, alice, settings)
        a.add(GenerationJob(project_id=uuid.UUID(first["id"]), user_id=alice.id, kind="plan", request="",
                            status="queued", usage={}, result={}))  # fmt: skip
        await a.flush()
        waiting = asyncio.create_task(_admit(b, alice, settings))
        await asyncio.sleep(0.5)
        assert not waiting.done()  # the second request waits for the first's decision
        await a.commit()
        with pytest.raises(Conflict):
            await waiting
        await b.rollback()
    async with get_sessionmaker()() as db:  # and the database refuses a second active step outright
        db.add(GenerationJob(project_id=uuid.UUID(second["id"]), user_id=alice.id, kind="plan", request="",
                             status="queued", usage={}, result={}))  # fmt: skip
        with pytest.raises(IntegrityError):
            await db.commit()


# ---------------------------------------------------------------------------------------------------------- S03
async def test_s03_the_daily_allowance_survives_cleanup_and_project_deletion(client, scripted, monkeypatch):
    from app.security.rate_limit import enforce_rate_limit, purge_expired_buckets

    monkeypatch.setattr(get_settings(), "rate_limit_generation_per_day", 2)
    monkeypatch.setattr(get_settings(), "rate_limit_generation_per_hour", 50)
    for _ in range(2):
        project = await _project(client)
        assert (await _run(client, project["id"], {"kind": "plan"}))["status"] == "succeeded"
        await client.delete(f"{BASE}/{project['id']}", headers=ALICE)  # deleting proposals frees nothing
    async with get_sessionmaker()() as db:
        await db.execute(update(GenerationAdmission).values(created_at=datetime.now(UTC) - timedelta(hours=5)))
        await db.commit()
        await purge_expired_buckets(db)
        await jobs.recover_generation_jobs(db)
        with pytest.raises(ValueError):  # a bucket window can never outlive the bucket cleanup
            await enforce_rate_limit(db, key="x", limit=1, window_seconds=86400)
    project = await _project(client)
    refused = await client.post(f"{BASE}/{project['id']}/jobs", json={"kind": "plan"}, headers=ALICE)
    assert refused.status_code == 429


# ---------------------------------------------------------------------------------------------------------- S04
async def test_s04_access_is_rechecked_before_any_evidence_is_stored(client, scripted):
    project = await _project(client)

    class RevokedDuringExtraction(GeneratorLLM):
        async def generate_json(self, *, system, prompt, schema, max_tokens):
            result = await super().generate_json(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens)
            if schema.__name__ == "_Findings":
                async with get_sessionmaker()() as db:
                    await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=False))
                    await db.commit()
            return result

    set_llm(RevokedDuringExtraction())
    try:
        job = await _run(client, project["id"], {"kind": "plan"})
    finally:
        async with get_sessionmaker()() as db:
            await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=True))
            await db.commit()
    assert job["status"] == "failed" and job["error"] == jobs.NO_ACCESS
    async with get_sessionmaker()() as db:
        assert (await db.execute(select(GenerationEvidence))).scalars().all() == []


# ---------------------------------------------------------------------------------------------------------- S05
def test_s05_an_unsupported_claim_never_survives_as_uncited_prose():
    paragraph = "Women were twice as likely to complete the schedule ⟦Eabcdef⟧. Distance matters ⟦E123456⟧."
    text, removed = checks.without_untraceable(paragraph, {"E123456"})
    assert removed == 1 and "twice" not in text and "⟦E123456⟧" in text
    assert checks.uncited_claim_problems("Shorter forms doubled participation.", planned_study=False)
    assert checks.uncited_claim_problems("Previous studies found that cost deters uptake.", planned_study=True)
    assert not checks.uncited_claim_problems("This study will establish the determinants.", planned_study=True)
    assert checks.table_problems("Table 1", [["Factor", "Effect"], ["Cost", "Cost reduced uptake"]], {}, "")


# ---------------------------------------------------------------------------------------------------------- S06
def test_s06_advice_carries_no_unchecked_empirical_claims():
    kept, removed = clean_advice(
        [
            "Shorter forms doubled participation. Participation was higher among women. "
            "It is known that reminders work. Use a 5% margin of error. Pilot the questionnaire first."
        ]
    )
    assert removed == 3
    assert kept == ["Use a 5% margin of error. Pilot the questionnaire first."]


# ---------------------------------------------------------------------------------------------------------- S07
async def test_s07_calls_are_stored_before_they_are_sent_and_discarded_answers_still_count(client, scripted):
    project = await _project(client)
    seen: list[int] = []

    class Watching(GeneratorLLM):
        async def generate_json(self, *, system, prompt, schema, max_tokens):
            async with get_sessionmaker()() as db:
                job = (await db.execute(select(GenerationJob))).scalars().first()
                seen.append(int((job.usage or {}).get("calls", 0)) if job else -1)
            return await super().generate_json(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens)

    set_llm(Watching())
    await _run(client, project["id"], {"kind": "plan"})
    assert seen[:3] == [1, 2, 3]  # each call was on record before it went out

    meter = Meter()
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    cut = {"model": "m", "usage": {"prompt_tokens": 5, "completion_tokens": 9},
           "choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}  # fmt: skip
    with metering(meter), respx.mock() as router:
        router.post(DeepSeekLLM.url).mock(return_value=httpx.Response(200, json=cut))
        with pytest.raises(AIOutputInvalid):
            await llm.generate_text(system="s", prompt="p", max_tokens=10)
    assert meter.completion_tokens == 9 and meter.http_calls == 1


# ---------------------------------------------------------------------------------------------------------- S08
def test_s08_the_generators_queue_and_worker_are_bound_to_the_environment(monkeypatch):
    spec = importlib.util.spec_from_file_location("release_checks_s08", BACKEND.parent / "deploy" / "release_checks.py")
    assert spec and spec.loader
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    production = rc.PROFILES["production"]
    assert rc.flag_problems("--update-env-vars=TASKS_GENERATION_QUEUE=paper-processing", production)
    assert rc.flag_problems("--update-env-vars=TASKS_GENERATION_QUEUE=paperaid-generation-staging", production)
    assert rc.flag_problems("--update-env-vars=TASKS_GENERATION_TARGET_URL=https://evil.example", production)
    assert not rc.flag_problems("--update-env-vars=TASKS_GENERATION_QUEUE=paperaid-generation", production)
    live = {**production["env"], "TASKS_GENERATION_QUEUE": production["env"]["TASKS_QUEUE"]}
    assert rc.routing_problems("service", live, production)

    from app.services.tasks import generation_queue_ready

    settings = get_settings()
    monkeypatch.setattr(settings, "tasks_backend", "cloud_tasks")
    monkeypatch.setattr(settings, "tasks_generation_queue", settings.tasks_queue)
    assert generation_queue_ready() is False


# ---------------------------------------------------------------------------------------------------------- S09
async def test_s09_waiting_for_a_slot_counts_against_the_deadline(monkeypatch):
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    full = asyncio.Semaphore(0)  # every connection slot is taken
    monkeypatch.setattr(providers._deepseek_pool, "get", lambda: (httpx.AsyncClient(), full))
    started = time.monotonic()
    with metering(Meter(deadline=time.monotonic() + 2)), pytest.raises(UpstreamError):
        await llm.generate_text(system="s", prompt="p", max_tokens=10)
    assert time.monotonic() - started < 5


async def test_s09_a_whole_attempt_has_one_deadline(client, scripted, monkeypatch):
    monkeypatch.setattr(jobs, "ATTEMPT_SECONDS", 2)
    monkeypatch.setattr(jobs, "ATTEMPT_GRACE", 0)
    project = await _project(client)

    async def stall() -> None:
        await asyncio.sleep(3)

    class Slow(GeneratorLLM):
        async def generate_json(self, *, system, prompt, schema, max_tokens):
            await stall()
            return await super().generate_json(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens)

    set_llm(Slow())
    job = await _run(client, project["id"], {"kind": "plan"})
    assert job["status"] == "failed" and job["error"] == jobs.OUT_OF_TIME


# ---------------------------------------------------------------------------------------------------------- S10
async def test_s10_a_retried_question_gets_its_own_answer(client):
    await _library_paper(client, ALICE, "Distance and completion", "Distance was associated with lower completion.")
    conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]
    url = f"/api/v1/assistant/conversations/{conversation}/messages"
    a, b = str(uuid.uuid4()), str(uuid.uuid4())

    class Echo(ChatLLM):
        async def generate_json(self, *, system, prompt, schema, max_tokens):
            answer, model = await super().generate_json(
                system=system, prompt=prompt, schema=schema, max_tokens=max_tokens
            )
            if schema.__name__ == "_Reply":
                data = json.loads(prompt.split("<paper_data>\n", 1)[1].rsplit("\n</paper_data>", 1)[0])
                answer.advice = [f"About: {data['message']}"]
            return answer, model

    set_llm(ChatLLM(fail=True))
    try:
        assert (
            await client.post(url, json={"content": "Question A", "client_id": a}, headers=ALICE)
        ).status_code == 502
        set_llm(Echo())
        answer_b = (await client.post(url, json={"content": "Question B", "client_id": b}, headers=ALICE)).json()
        retry_a = (await client.post(url, json={"content": "Question A", "client_id": a}, headers=ALICE)).json()
    finally:
        set_llm(None)
    assert "About: Question B" in answer_b["reply"]["content"]
    assert "About: Question A" in retry_a["reply"]["content"]  # never B's answer
    async with get_sessionmaker()() as db:
        answers = (await db.execute(select(AssistantMessage).where(AssistantMessage.role == "assistant"))).scalars()
        assert all(m.reply_to is not None for m in answers)


async def test_s10_a_late_failure_never_frees_a_newer_turn(client):
    from app.services import assistant

    conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]
    async with get_sessionmaker()() as db:
        row = await assistant.locked(db, uuid.UUID(conversation))
        assert row is not None
        old = await assistant.accept(db, row, "First", None)
        row = await assistant.locked(db, uuid.UUID(conversation))
        assert row is not None
        row.pending_since = datetime.now(UTC) - timedelta(minutes=10)  # the first turn was abandoned
        await db.commit()
        row = await assistant.locked(db, uuid.UUID(conversation))
        assert row is not None
        await assistant.accept(db, row, "Second", None)
        await assistant.release(db, uuid.UUID(conversation), old.token)  # the abandoned turn fails late
        row = await assistant.locked(db, uuid.UUID(conversation))
        assert row is not None and row.pending_since is not None  # the newer turn still holds it
        await db.commit()


# ---------------------------------------------------------------------------------------------------------- S11
async def test_s11_both_shapes_of_the_first_migration_reach_one_schema(monkeypatch):
    from alembic import command
    from alembic.config import Config

    base = conftest._base_uri
    settings = get_settings()
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))

    def columns(url: str) -> set[tuple[str, str]]:
        with psycopg.connect(url) as conn:
            rows = conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
            ).fetchall()
        return {(r[0], r[1]) for r in rows}

    shapes = {}
    for shape in ("original", "interim"):
        name = f"paperaid_s11_{shape}"
        with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            conn.execute(f'CREATE DATABASE "{name}"')
        url = f"{base}/{name}"
        monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://" + url.split("://", 1)[1])
        await asyncio.to_thread(command.upgrade, cfg, "d4c9e2a7b815")
        if shape == "interim":  # what the amended first revision created (staging)
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute("ALTER TABLE research_projects DROP COLUMN document_id")
                conn.execute(
                    "ALTER TABLE generation_jobs ADD COLUMN queued_at timestamptz NOT NULL DEFAULT now(), "
                    "ADD COLUMN base_plan_version integer, ADD COLUMN usage jsonb NOT NULL DEFAULT '{}', "
                    "ADD COLUMN result jsonb NOT NULL DEFAULT '{}'"
                )
                conn.execute("ALTER TABLE generation_evidence ADD COLUMN identity varchar(64) NOT NULL")
                conn.execute(
                    "ALTER TABLE generation_evidence ADD CONSTRAINT uq_generation_evidence_identity "
                    "UNIQUE (project_id, identity)"
                )
                conn.execute("ALTER TABLE assistant_conversations ADD COLUMN pending_since timestamptz")
                conn.execute("ALTER TABLE assistant_messages ADD COLUMN client_id uuid")
        await asyncio.to_thread(command.upgrade, cfg, "head")
        shapes[shape] = columns(url)
        await asyncio.to_thread(command.downgrade, cfg, "d4c9e2a7b815")
        await asyncio.to_thread(command.upgrade, cfg, "head")
        assert columns(url) == shapes[shape]
        with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    assert shapes["original"] == shapes["interim"]
    assert ("generation_jobs", "usage") in shapes["original"]
    assert ("research_projects", "document_id") not in shapes["original"]
    assert ("assistant_messages", "reply_to") in shapes["original"]


# ---------------------------------------------------------------------------------------------------------- S12
async def test_s12_the_export_keeps_attached_but_uncited_sources(client):
    paper_id = await _library_paper(client, ALICE, "Attached only", "An abstract that is long enough to keep.")
    doc = (await client.post("/api/v1/documents", json={"title": "Draft"}, headers=ALICE)).json()
    attached = await client.put(f"/api/v1/documents/{doc['id']}/sources/{paper_id}", headers=ALICE)
    assert attached.status_code == 204
    archive = zipfile.ZipFile(io.BytesIO((await client.get("/api/v1/me/export", headers=ALICE)).content))
    data = json.loads(archive.read(f"documents/{doc['id']}.json"))
    assert [s["paper_id"] for s in data["sources"]] == [paper_id]


# ---------------------------------------------------------------------------------------------------------- S13
async def test_s13_an_arxiv_only_result_links_to_its_catalogue_record(client):
    from app.api.routes.discovery import _results

    async with get_sessionmaker()() as db:
        paper = Paper(title="A preprint", visibility=PaperVisibility.PUBLIC, arxiv_id="2301.00001")
        db.add(paper)
        await db.commit()
        results = await _results(db, [ScholarlyWork(title="A preprint", arxiv_id="arXiv:2301.00001v2")])
    assert results[0].library_paper_id == paper.id


# ---------------------------------------------------------------------------------------------------------- S14
async def test_s14_no_connection_is_held_while_the_citation_engine_runs(client, monkeypatch):
    from app.api.routes import papers as papers_route
    from app.services.citations.csl import format_citations as real

    paper_id = await _library_paper(client, ALICE, "Held connections", "An abstract that is long enough to keep.")
    held: list[int] = []

    async def watching(*args, **kwargs):
        held.append(get_engine().sync_engine.pool.checkedout())
        return await real(*args, **kwargs)

    monkeypatch.setattr(papers_route, "format_citations", watching)
    response = await client.get(f"/api/v1/papers/{paper_id}/cite", headers=ALICE)
    assert response.status_code == 200 and held and held[0] <= 1  # at most the request's own, already returned


# ---------------------------------------------------------------------------------------------------------- S15
async def test_s15_a_stated_participant_target_survives_regeneration(client, scripted):
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    plan = view["plan"]
    plan["sample_size"].update(
        {
            "method": "AUTHOR_STATED",
            "stated": 20,
            "rationale": "Twenty key informants cover every ward.",
            "population": None,
            "population_source": "",
        }
    )
    saved = await client.put(
        f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": view["plan_version"]}, headers=ALICE
    )
    assert saved.status_code == 200 and saved.json()["inputs"]["expected_participants"] == 20
    inputs = ProposalInputs.model_validate(saved.json()["inputs"])
    regenerated = ProposalPlan.model_validate({**plan, "sample_size": {**plan["sample_size"], "stated": 99,
                                                                       "rationale": "drafted"}})  # fmt: skip
    kept = pipeline._student_figures_only(regenerated, inputs)
    assert kept.sample_size.stated == 20 and kept.sample_size.rationale == "Twenty key informants cover every ward."


# ---------------------------------------------------------------------------------------------------------- S16
async def test_s16_a_negative_review_always_needs_acknowledgment(client, scripted):
    class Unconvinced(GeneratorLLM):
        def planreview(self, data):
            return {"approved": False, "issues": []}

    set_llm(Unconvinced())
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    assert view["plan_review"]["approved"] is False and view["plan_review"]["issues"] == [pipeline.NOT_APPROVED]
    async with get_sessionmaker()() as db:  # a plan with nothing assumed: only the verdict needs confirming
        row = await db.get(ResearchProject, uuid.UUID(project["id"]))
        assert row is not None
        row.plan = {**row.plan, "sampling_assumed": []}
        await db.commit()
    refused = await client.post(
        f"{BASE}/{project['id']}/plan/approve", json={"base_version": view["plan_version"]}, headers=ALICE
    )
    assert refused.status_code == 422
    accepted = await client.post(
        f"{BASE}/{project['id']}/plan/approve",
        json={"base_version": view["plan_version"], "acknowledged": True},
        headers=ALICE,
    )
    assert accepted.status_code == 200


# ---------------------------------------------------------------------------------------------------------- S17
def test_s17_a_revision_keeps_the_warnings_of_sections_it_did_not_touch():
    from tests.test_generator_domain import plan as make_plan

    plan = make_plan()
    snap = pipeline.Snapshot(
        project_id=uuid.uuid4(),
        rulebook_id="ucu-2018-v2",
        title="t",
        inputs=ProposalInputs(topic="Mobile money use among small traders", level="MASTERS"),
        plan=plan,
        plan_version=1,
        plan_status="approved",
        sections={"1": {"sections": {"background": {"heading": "1.1 Background", "texts": ["Earlier text."],
                                                     "table": None, "depends": {},
                                                     "unresolved": ["The gap is not tied to the evidence."]}}}},
        title_page={},
    )  # fmt: skip
    sections = pipeline.rulebook.sections(snap.rulebook_id, 1, "MASTERS", plan)
    justification = next(s for s in sections if s.key == "justification")
    background = next(s for s in sections if s.key == "background")
    revised = pipeline.Written([justification, background], {"justification": ["New text."], "background": []},
                               {}, [], revised={"justification"})  # fmt: skip
    merged = pipeline.merge(snap, plan, 1, revised)
    assert merged.unresolved["background"] == ["The gap is not tied to the evidence."]
    assert merged.texts["background"] == ["Earlier text."] and merged.revised == {"justification"}
    stamps = pipeline.section_stamps(1, merged, plan, snap.sections["1"]["sections"])
    assert stamps["background"]["unresolved"] == ["The gap is not tied to the evidence."]
    assert publish  # the renderer prints merged.unresolved above each section
