"""The AI assistant (chatbot): it cites only papers from the person's own library, code removes any citation the model
typed or any paper it was not given, conversations are private, and without AI nothing is stood in."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.config import get_settings
from app.db.models import AssistantConversation, AssistantMessage, LibraryItem, Paper, PaperVisibility, User
from app.db.session import get_sessionmaker
from app.errors import UpstreamError
from app.services.ai.providers import set_llm
from tests.conftest import ALICE, BOB

ABSTRACT = "Distance to the health facility was associated with lower malaria vaccine completion among caregivers."


class ChatLLM:
    """Answers like a careless model: a finding in the advice, a claim with a quote that is not in the abstract, a
    claim citing a paper it was never given, and one properly grounded claim."""

    model = "fake-deepseek"

    def __init__(self, fail: bool = False) -> None:
        self.payloads: list[dict] = []
        self.fail = fail

    async def generate_text(self, *, system, prompt, max_tokens):  # pragma: no cover - not used
        raise AssertionError("not expected")

    async def generate_json(self, *, system, prompt, schema, max_tokens):
        if schema.__name__ == "ClaimVerdicts":  # the independent support check
            count = prompt.count("<claim number=")
            return schema.model_validate(
                {"verdicts": [{"index": i, "supported": True} for i in range(1, count + 1)]}
            ), self.model
        if self.fail:
            raise UpstreamError("The AI provider is having problems. Please retry shortly.")
        data = json.loads(prompt.split("<paper_data>\n", 1)[1].rsplit("\n</paper_data>", 1)[0])
        self.payloads.append(data)
        answer = {
            "advice": [
                "A cross-sectional design suits this question. Studies show that distance halves uptake everywhere.",
                "Smith (2020) is the classic reference here, see 10.1000/xyz.",
            ],
            "claims": [
                {
                    "text": "Distance was associated with lower vaccine completion.",
                    "evidence_ids": ["E1"],
                    "quotes": ["Distance to the health facility was associated with lower malaria vaccine completion"],
                    "starts_paragraph": True,
                },
                {
                    "text": "Distance reduced completion by 40%.",
                    "evidence_ids": ["E1"],
                    "quotes": ["completion fell by 40% with every kilometre"],
                    "starts_paragraph": False,
                },
                {
                    "text": "Another study agrees.",
                    "evidence_ids": ["E9"],
                    "quotes": ["anything at all here"],
                    "starts_paragraph": False,
                },
            ],
            "library_covers": True,
        }
        return schema.model_validate(answer), self.model


async def _library_paper(client, headers, title: str, abstract: str) -> str:
    """A paper in this person's library (signing in once creates the account)."""
    await client.get("/api/v1/me", headers=headers)
    email = "alice@example.edu" if headers is ALICE else "bob@example.edu"
    async with get_sessionmaker()() as db:
        from sqlalchemy import select

        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        paper = Paper(
            title=title,
            abstract=abstract,
            year=2023,
            visibility=PaperVisibility.PUBLIC,
            doi="10.1/" + title.lower().replace(" ", "-"),
        )
        db.add(paper)
        await db.flush()
        db.add(LibraryItem(user_id=user.id, paper_id=paper.id))
        await db.commit()
        return str(paper.id)


async def test_answers_cite_only_the_persons_library_and_typed_or_unknown_citations_are_removed(client):
    alice_paper = await _library_paper(client, ALICE, "Distance and vaccine completion", ABSTRACT)
    await _library_paper(client, BOB, "Distance and vaccine completion in Kenya", ABSTRACT)  # Bob's, never Alice's
    llm = ChatLLM()
    set_llm(llm)
    try:
        conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()
        response = await client.post(
            f"/api/v1/assistant/conversations/{conversation['id']}/messages",
            json={"content": "Does distance affect malaria vaccine completion?"},
            headers=ALICE,
        )
        assert response.status_code == 200, response.text
        reply = response.json()["reply"]
        content = reply["content"]
        assert "Distance was associated with lower vaccine completion [E1]." in content  # the grounded claim
        assert "40%" not in content and "[E9]" not in content and "Another study" not in content
        assert "Studies show" not in content and "Smith (2020)" not in content and "10.1000" not in content
        assert "cross-sectional design" in content  # advice in its own words stays
        assert "2 statements were removed" in content  # said plainly, never silently
        assert reply["model"] == "fake-deepseek"  # labelled as AI-generated in the interface
        assert reply["citations"] == [
            {"marker": "E1", "paper_id": alice_paper, "title": "Distance and vaccine completion", "year": 2023}
        ]
        evidence = llm.payloads[0]["evidence"]
        assert [e["title"] for e in evidence] == ["Distance and vaccine completion"]  # only Alice's library
        assert response.json()["conversation"]["title"].startswith("Does distance affect")

        # The next turn carries the conversation so far.
        await client.post(
            f"/api/v1/assistant/conversations/{conversation['id']}/messages",
            json={"content": "And how should I sample?"},
            headers=ALICE,
        )
        assert [m["role"] for m in llm.payloads[1]["conversation"]] == ["user", "assistant"]
        detail = (await client.get(f"/api/v1/assistant/conversations/{conversation['id']}", headers=ALICE)).json()
        assert len(detail["messages"]) == 4

        # Private to its owner.
        assert (
            await client.get(f"/api/v1/assistant/conversations/{conversation['id']}", headers=BOB)
        ).status_code == 404
        assert (await client.get("/api/v1/assistant/conversations", headers=BOB)).json() == []
        assert (
            await client.delete(f"/api/v1/assistant/conversations/{conversation['id']}", headers=ALICE)
        ).status_code == 204
        assert (
            await client.get(f"/api/v1/assistant/conversations/{conversation['id']}", headers=ALICE)
        ).status_code == 404
    finally:
        set_llm(None)


async def test_without_ai_the_assistant_says_so_and_keeps_nothing_invented(client):
    set_llm(None)
    assert (await client.get("/api/v1/assistant/status", headers=ALICE)).json() == {"ai": False, "enabled": True}
    conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()
    response = await client.post(
        f"/api/v1/assistant/conversations/{conversation['id']}/messages", json={"content": "Hello"}, headers=ALICE
    )
    assert response.status_code == 503 and response.json()["error"]["code"] == "AI_NOT_CONFIGURED"
    detail = (await client.get(f"/api/v1/assistant/conversations/{conversation['id']}", headers=ALICE)).json()
    assert detail["messages"] == []  # nothing stored, no stand-in reply


async def _conversation(client) -> str:
    return (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()["id"]


async def test_a_retried_message_is_answered_once(client):
    """RG18: the same client id (a request retried after a lost response) never asks the model twice."""
    await _library_paper(client, ALICE, "Distance and completion", ABSTRACT)
    llm = ChatLLM()
    set_llm(llm)
    try:
        conversation = await _conversation(client)
        body = {"content": "Does distance matter?", "client_id": str(uuid.uuid4())}
        url = f"/api/v1/assistant/conversations/{conversation}/messages"
        first = await client.post(url, json=body, headers=ALICE)
        again = await client.post(url, json=body, headers=ALICE)
        assert first.status_code == again.status_code == 200
        assert first.json()["reply"]["id"] == again.json()["reply"]["id"] and len(llm.payloads) == 1
        detail = (await client.get(f"/api/v1/assistant/conversations/{conversation}", headers=ALICE)).json()
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    finally:
        set_llm(None)


async def test_a_conversation_answers_one_message_at_a_time_and_a_failure_frees_it(client):
    conversation = await _conversation(client)
    url = f"/api/v1/assistant/conversations/{conversation}/messages"
    set_llm(ChatLLM(fail=True))
    try:
        failed = await client.post(url, json={"content": "First question"}, headers=ALICE)
        assert failed.status_code == 502, failed.text
        async with get_sessionmaker()() as db:
            row = await db.get(AssistantConversation, uuid.UUID(conversation))
            assert row is not None and row.pending_since is None  # a failure never leaves it busy
            stored = (await db.execute(select(AssistantMessage.content))).scalars().all()
            assert "First question" in stored  # the question is kept
            row.pending_since = datetime.now(UTC)  # another answer is being written
            await db.commit()
        set_llm(ChatLLM())
        busy = await client.post(url, json={"content": "Second question"}, headers=ALICE)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "ASSISTANT_BUSY"
        blank = await client.post(url, json={"content": "   "}, headers=ALICE)
        assert blank.status_code == 422
    finally:
        set_llm(None)


async def test_the_assistant_switch_and_its_own_allowance(client, monkeypatch):
    """RG25: off by default; RG18: its own rate limit, separate from the other AI features."""
    set_llm(ChatLLM())
    try:
        conversation = await _conversation(client)
        url = f"/api/v1/assistant/conversations/{conversation}/messages"
        monkeypatch.setattr(get_settings(), "assistant_enabled", False)
        off = await client.post(url, json={"content": "Hello there"}, headers=ALICE)
        assert off.status_code == 503 and off.json()["error"]["code"] == "AI_FEATURE_OFF"
        assert (await client.get("/api/v1/assistant/status", headers=ALICE)).json() == {"ai": False, "enabled": False}
        monkeypatch.setattr(get_settings(), "assistant_enabled", True)
        monkeypatch.setattr(get_settings(), "rate_limit_assistant_per_min", 1)
        assert (await client.post(url, json={"content": "Hello there"}, headers=ALICE)).status_code == 200
        limited = await client.post(url, json={"content": "Hello again"}, headers=ALICE)
        assert limited.status_code == 429
    finally:
        set_llm(None)
