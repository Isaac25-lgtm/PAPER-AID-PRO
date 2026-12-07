"""Regression tests for the PaperAid AI release audit (docs/PAPERAID_V2_PAPERAID_AI_RELEASE_AUDIT.md), PA08-PA19
(PA20 is the pinned-clock rewrite of the per-caller limit test in test_audit_fixes.py). Real PostgreSQL, mocked
providers. No network, no key."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import respx
from sqlalchemy import select, update

from app.config import get_settings
from app.db.models import (
    AssistantConversation,
    AssistantMessage,
    Document,
    GenerationEvidence,
    Paper,
    PaperVisibility,
    PrivateDetail,
    User,
)
from app.db.session import get_engine, get_sessionmaker
from app.services import assistant, privacy
from app.services.ai import providers
from app.services.ai.providers import DeepSeekLLM, Meter, metering, set_embedder, set_llm
from app.services.generator import jobs, pipeline, rulebook
from app.services.generator.models import ProposalInputs, ProposalPlan
from app.services.scholarly.models import ScholarlyWork
from tests import conftest
from tests.conftest import ALICE
from tests.test_assistant import ChatLLM, _library_paper
from tests.test_generator_api import INPUTS, GeneratorLLM, _project, _run
from tests.test_generator_api import scripted as scripted
from tests.test_generator_audit import _approved, _job
from tests.test_generator_reaudit import COVER, Recording

BASE = "/api/v1/generator/projects"
BACKEND = Path(__file__).resolve().parents[1]


async def _alice() -> User:
    async with get_sessionmaker()() as db:
        return (await db.execute(select(User).where(User.email == "alice@example.edu"))).scalar_one()


# ---------------------------------------------------------------------------------------------------------- PA08
async def test_pa08_chapters_stay_protected_after_their_proposal_is_deleted(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_autocomplete_enabled", True)
    project = (await client.post(BASE, json={"inputs": INPUTS, "title_page": COVER}, headers=ALICE)).json()
    doc = (await client.post("/api/v1/documents", json={"title": "Chapter One"}, headers=ALICE)).json()
    assert (await client.delete(f"{BASE}/{project['id']}", headers=ALICE)).status_code == 204
    llm = Recording()
    set_llm(llm)
    try:
        cover = "Registration number: 2026/MPH/0042. Supervisor: Dr Peter Okello. By Grace Nakato."
        done = await client.post(
            "/api/v1/ai/complete", json={"document_id": doc["id"], "preceding_text": cover}, headers=ALICE
        )
    finally:
        set_llm(None)
    assert done.status_code == 200
    sent = "\n".join(llm.prompts)
    assert "2026/MPH/0042" not in sent and "Okello" not in sent and "Nakato" not in sent
    async with get_sessionmaker()() as db:  # kept on the account, listed in the export
        details = set((await db.execute(select(PrivateDetail.detail))).scalars())
    assert {"Grace Nakato", "2026/MPH/0042", "Dr Peter Okello"} <= details
    export = await client.get("/api/v1/me/export", headers=ALICE)
    import io
    import zipfile

    profile = json.loads(zipfile.ZipFile(io.BytesIO(export.content)).read("profile.json"))
    assert "2026/MPH/0042" in profile["private_details"]


# ---------------------------------------------------------------------------------------------------------- PA09
def test_pa09_only_placeholders_issued_in_this_request_are_restored():
    private = privacy.Redaction(['Grace "GN" Nakato', "2026/MPH/0042", "Peter Okello"])
    sent = private.redact('Cover: Grace "GN" Nakato \\ 2026/MPH/0042')
    assert "Nakato" not in sent and "0042" not in sent
    issued = sorted(private.issued)
    unissued = next(n for n in range(1, 4) if n not in issued)
    reply = f"{sent} [private detail {unissued}] [private detail 99]"
    restored = private.restore(reply)
    assert 'Grace "GN" Nakato' in restored and "2026/MPH/0042" in restored
    assert f"[private detail {unissued}]" in restored and "[private detail 99]" in restored  # left as written
    assert "Peter Okello" not in restored  # never sent, never inserted


# ---------------------------------------------------------------------------------------------------------- PA10
PROCEDURAL = "Studies that use mixed methods need a coding plan."
EMPIRICAL = "Respondents preferred shorter forms."


async def test_pa10_a_chapter_keeps_guidance_and_drops_unsupported_claims(client, scripted):
    class Mixed(GeneratorLLM):
        def sections(self, data):
            out = super().sections(data)
            for section in out["sections"]:
                section["paragraphs"] = [f"{section['paragraphs'][0]} {PROCEDURAL} {EMPIRICAL}"]
            return out

    set_llm(Mixed())
    project = await _project(client)
    await _approved(client, project["id"])
    job = await _run(client, project["id"], {"kind": "chapter", "chapter": 1})
    assert job["status"] == "succeeded", job
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    doc = (await client.get(f"/api/v1/documents/{view['chapters'][0]['document_id']}", headers=ALICE)).json()
    text = json.dumps(doc["content"])
    assert PROCEDURAL in text and EMPIRICAL not in text


async def test_pa10_the_assistant_keeps_guidance_and_drops_unsupported_claims(client):
    class Advising(ChatLLM):
        async def generate_json(self, *, system, prompt, schema, max_tokens):
            answer, model = await super().generate_json(
                system=system, prompt=prompt, schema=schema, max_tokens=max_tokens
            )
            if schema.__name__ == "_Reply":
                answer.advice = [f"{PROCEDURAL} {EMPIRICAL}"]
                answer.claims = []
            return answer, model

    set_llm(Advising())
    try:
        conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]
        reply = await client.post(
            f"/api/v1/assistant/conversations/{conversation}/messages", json={"content": "Advice?"}, headers=ALICE
        )
    finally:
        set_llm(None)
    content = reply.json()["reply"]["content"]
    assert PROCEDURAL in content and EMPIRICAL not in content


def test_pa10_rules_on_a_mixed_diagnostic_set():
    from app.services.generator.checks import reports_research, table_problems

    empirical = [
        EMPIRICAL,
        "Shorter forms doubled participation.",
        "Participation was higher among women than men.",
        "Evidence suggests that reminders improve response.",
        "It is well established that cost deters uptake.",
        "The pilot reduced costs by a third.",
        "Farmers who received training adopted the method faster.",
        "Women are more likely to complete the schedule.",
    ]
    procedural = [
        PROCEDURAL,
        "Document the reduced budget.",
        "Use a 5% margin of error.",
        "You should pilot the questionnaire first.",
        "A cross-sectional design measures exposure and outcome at one time.",
        "This study will establish the determinants of uptake.",
        "Data were collected using a structured questionnaire.",
        "It is important to justify the sample size.",
    ]
    assert [s for s in empirical if not reports_research(s)] == []
    assert [s for s in procedural if reports_research(s)] == []
    # A work plan is never rejected for its wording; a cell asserting an effect is.
    assert not table_problems("Work plan", [["Activity", "Cost"], ["Document the reduced budget", "100"]], {}, "100")
    assert table_problems("Effects", [["Factor", "Effect"], ["Cost", "Cost reduced uptake"]], {}, "")


# ---------------------------------------------------------------------------------------------------------- PA11
async def test_pa11_a_revocation_is_ordered_after_an_evidence_write_already_checked(client, scripted, monkeypatch):
    project = await _project(client)
    real = pipeline.upsert_public_paper
    observed: dict[str, bool] = {}

    async def revoke() -> None:
        async with get_sessionmaker()() as db:
            await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=False))
            await db.commit()

    async def upsert(db, work, *, created_by, commit=True):
        if "started" not in observed:
            observed["started"] = True
            revoking = asyncio.create_task(revoke())
            await asyncio.sleep(0.5)
            observed["revocation_waited"] = not revoking.done()  # held back by the write's account lock
            observed["task"] = revoking  # type: ignore[assignment]
        return await real(db, work, created_by=created_by, commit=commit)

    monkeypatch.setattr(pipeline, "upsert_public_paper", upsert)
    try:
        job = await _run(client, project["id"], {"kind": "plan"})
        await observed["task"]  # type: ignore[misc]
    finally:
        async with get_sessionmaker()() as db:
            await db.execute(update(User).where(User.email == "alice@example.edu").values(is_active=True))
            await db.commit()
    assert observed["revocation_waited"] is True
    assert job["status"] == "failed" and job["error"] == jobs.NO_ACCESS  # stopped at the next check
    async with get_sessionmaker()() as db:  # only the write that was checked before the revocation exists
        needs = {e.need for e in (await db.execute(select(GenerationEvidence))).scalars()}
    assert len(needs) <= 1


async def test_pa11_a_provider_retry_asks_the_worker_again_first():
    calls: list[str] = []

    async def before_retry() -> None:
        calls.append("checked")

    meter = Meter(before_retry=before_retry)
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    ok = {"model": "m", "choices": [{"finish_reason": "stop", "message": {"content": "Fine."}}]}
    with metering(meter), respx.mock() as router:
        router.post(DeepSeekLLM.url).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=ok)])
        original = asyncio.sleep

        async def instant(delay, *args, **kwargs):
            await original(0)

        asyncio.sleep = instant  # type: ignore[assignment]
        try:
            await llm.generate_text(system="s", prompt="p", max_tokens=10)
        finally:
            asyncio.sleep = original  # type: ignore[assignment]
    assert calls == ["checked"]


# ---------------------------------------------------------------------------------------------------------- PA12
async def test_pa12_two_finished_attempts_never_leave_the_chat_busy(client):
    set_llm(ChatLLM())
    try:
        conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]
        alice = await _alice()
        key = uuid.uuid4()
        async with get_sessionmaker()() as db:
            row = await assistant.locked(db, uuid.UUID(conversation))
            assert row is not None
            first = await assistant.accept(db, row, "Question", key)
            row = await assistant.locked(db, uuid.UUID(conversation))
            assert row is not None
            row.pending_since = datetime.now(UTC) - timedelta(minutes=10)  # the first attempt looks abandoned
            await db.commit()
            row = await assistant.locked(db, uuid.UUID(conversation))
            assert row is not None
            second = await assistant.accept(db, row, "Question", key)  # the retry: same question, new turn
            await assistant.reply(db, alice, uuid.UUID(conversation), first.question, first.token)  # old one first
            await assistant.reply(db, alice, uuid.UUID(conversation), second.question, second.token)
            convo = await db.get(AssistantConversation, uuid.UUID(conversation), populate_existing=True)
            assert convo is not None and convo.pending_since is None
        follow_up = await client.post(
            f"/api/v1/assistant/conversations/{conversation}/messages", json={"content": "Next one"}, headers=ALICE
        )
        assert follow_up.status_code == 200
    finally:
        set_llm(None)


# ---------------------------------------------------------------------------------------------------------- PA13
async def test_pa13_every_reader_shows_answers_with_their_questions(client):
    conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]
    cid = uuid.UUID(conversation)
    now = datetime.now(UTC)
    async with get_sessionmaker()() as db:
        qa = AssistantMessage(conversation_id=cid, role="user", content="A?", created_at=now)
        qb = AssistantMessage(conversation_id=cid, role="user", content="B?", created_at=now + timedelta(seconds=1))
        db.add_all([qa, qb])
        await db.flush()
        db.add_all(
            [
                AssistantMessage(conversation_id=cid, role="assistant", content="About B", reply_to=qb.id,
                                 created_at=now + timedelta(seconds=2)),
                AssistantMessage(conversation_id=cid, role="assistant", content="About A", reply_to=qa.id,
                                 created_at=now + timedelta(seconds=3)),
            ]
        )  # fmt: skip
        await db.commit()
        qa_id = qa.id
    detail = (await client.get(f"/api/v1/assistant/conversations/{conversation}", headers=ALICE)).json()
    assert [m["content"] for m in detail["messages"]] == ["A?", "About A", "B?", "About B"]
    assert detail["messages"][1]["reply_to"] == str(qa_id)
    async with get_sessionmaker()() as db:
        context = [m.content for m in assistant.ordered_turns(await assistant.history(db, cid))]
    assert context == ["A?", "About A", "B?", "About B"]


# ---------------------------------------------------------------------------------------------------- PA14, PA15
async def test_pa14_pa15_the_forward_migrations_handle_populated_and_shadowed_databases(monkeypatch):
    from alembic import command
    from alembic.config import Config

    base = conftest._base_uri
    name = "paperaid_pa14"
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    url = f"{base}/{name}"
    monkeypatch.setattr(get_settings(), "database_url", "postgresql+psycopg://" + url.split("://", 1)[1])
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    await asyncio.to_thread(command.upgrade, cfg, "d4c9e2a7b815")
    user, p1, p2 = (uuid.uuid4() for _ in range(3))
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO users (id, firebase_uid, email, role, email_verified, is_active) "
            "VALUES (%s, 'u', 'u@x.edu', 'user', true, true)",
            (user,),
        )
        for project in (p1, p2):
            conn.execute(
                "INSERT INTO research_projects (id, user_id, title, level, rulebook_id, inputs, title_page) "
                "VALUES (%s, %s, 't', 'MASTERS', 'ucu-2018-v2', '{}', %s)",
                (project, user, json.dumps({"student_name": "Grace Nakato", "reg_number": "2026/MPH/0042"})),
            )
            conn.execute(
                "INSERT INTO generation_jobs (id, project_id, user_id, kind, status) VALUES (%s, %s, %s, 'plan', "
                "'queued')",
                (uuid.uuid4(), project, user),
            )
        # A same-named constraint on another schema's table must not hide the real one (PA15).
        conn.execute("CREATE SCHEMA shadow")
        conn.execute(
            "CREATE TABLE shadow.other (a int, b int, CONSTRAINT uq_generation_evidence_identity UNIQUE (a, b))"
        )
    await asyncio.to_thread(command.upgrade, cfg, "head")
    with psycopg.connect(url) as conn:
        active = conn.execute("SELECT count(*) FROM generation_jobs WHERE status IN ('queued','running')").fetchone()
        closed = conn.execute("SELECT error FROM generation_jobs WHERE status = 'failed'").fetchall()
        constraint = conn.execute(
            "SELECT count(*) FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid JOIN pg_namespace n "
            "ON n.oid = t.relnamespace WHERE c.conname = 'uq_generation_evidence_identity' "
            "AND t.relname = 'generation_evidence' AND n.nspname = 'public'"
        ).fetchone()
        details = {r[0] for r in conn.execute("SELECT detail FROM private_details").fetchall()}
        index = conn.execute("SELECT 1 FROM pg_indexes WHERE indexname = 'ix_papers_arxiv_canonical'").fetchone()
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    assert active == (1,) and len(closed) == 1 and "only one step" in closed[0][0]  # PA14, deterministically
    assert constraint == (1,)  # PA15
    assert {"Grace Nakato", "2026/MPH/0042"} <= details  # PA08 backfill
    assert index is not None  # PA16


# ---------------------------------------------------------------------------------------------------------- PA16
async def test_pa16_arxiv_ids_match_in_both_directions(client):
    from app.api.routes.discovery import _results

    async with get_sessionmaker()() as db:
        stored = Paper(title="Versioned", visibility=PaperVisibility.PUBLIC, arxiv_id="arXiv:2301.00001v2")
        plain = Paper(title="Plain", visibility=PaperVisibility.PUBLIC, arxiv_id="2302.00002")
        db.add_all([stored, plain])
        await db.commit()
        results = await _results(
            db,
            [
                ScholarlyWork(title="Versioned", arxiv_id="2301.00001"),
                ScholarlyWork(title="Plain", arxiv_id="arXiv:2302.00002v3"),
            ],
        )
    assert [r.library_paper_id for r in results] == [stored.id, plain.id]


# ---------------------------------------------------------------------------------------------------------- PA17
async def test_pa17_only_the_students_own_reason_justifies_a_stated_target(client, scripted):
    project = await _project(client)
    await _run(client, project["id"], {"kind": "plan"})
    view = (await client.get(f"{BASE}/{project['id']}", headers=ALICE)).json()
    plan = view["plan"]
    plan["sample_size"].update({"method": "AUTHOR_STATED", "stated": 20, "rationale": "", "population": None,
                                "population_source": ""})  # fmt: skip
    saved = (
        await client.put(
            f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": view["plan_version"]}, headers=ALICE
        )
    ).json()
    inputs = ProposalInputs.model_validate(saved["inputs"])
    drafted = ProposalPlan.model_validate(
        {**plan, "sample_size": {**plan["sample_size"], "rationale": "A model's reason."}}
    )
    regenerated = pipeline._student_figures_only(drafted, inputs)
    assert regenerated.sample_size.rationale == ""  # never the model's text
    assert any("Say why" in p for p in rulebook.plan_problems("ucu-2018-v2", regenerated, "MASTERS"))
    plan["sample_size"].update({"method": "YAMANE", "stated": None, "population": 1200,
                                "population_source": "Register, 2026"})  # fmt: skip
    switched = (
        await client.put(
            f"{BASE}/{project['id']}/plan", json={"plan": plan, "base_version": saved["plan_version"]}, headers=ALICE
        )
    ).json()
    assert switched["inputs"]["expected_participants"] is None and switched["inputs"]["sample_rationale"] == ""


# ---------------------------------------------------------------------------------------------------------- PA18
def test_pa18_a_legacy_section_is_marked_for_review_rather_than_shown_clean():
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
        sections={"1": {"sections": {"background": {"heading": "1.1", "texts": ["Old."], "table": None,
                                                     "depends": {}}}}},
        title_page={},
    )  # fmt: skip
    sections = rulebook.sections(snap.rulebook_id, 1, "MASTERS", plan)
    justification = next(s for s in sections if s.key == "justification")
    merged = pipeline.merge(
        snap, plan, 1, pipeline.Written([justification], {"justification": ["New."]}, {}, [], revised={"justification"})
    )
    assert merged.unresolved["background"] == [pipeline.LEGACY_REVIEW]


# ---------------------------------------------------------------------------------------------------------- PA19
async def test_pa19_no_connection_waits_on_the_embedding_provider(client):
    from app.services.search import search_evidence_corrected

    held: list[int] = []

    class Watching:
        model = "watching"

        async def embed(self, texts, *, task):
            held.append(get_engine().sync_engine.pool.checkedout())
            return [[0.0] * 1536 for _ in texts]

    paper_id = uuid.UUID(await _library_paper(client, ALICE, "Embedded", "An abstract that is long enough to keep."))
    set_embedder(Watching())
    try:
        async with get_sessionmaker()() as db:
            await db.execute(select(Document).limit(1))  # the caller has read something: a transaction is open
            await search_evidence_corrected(db, "distance", [paper_id], use_embeddings=True)
    finally:
        set_embedder(None)
    assert held and held[0] == 0


# ------------------------------------------------------------------------------------------- shared: PA11 import
assert providers.Meter and _job  # the fixtures above import these for their side effects
