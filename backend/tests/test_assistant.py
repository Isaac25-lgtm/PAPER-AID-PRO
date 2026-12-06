"""The AI assistant (chatbot): it cites only papers from the person's own library, code removes any citation the model
typed or any paper it was not given, conversations are private, and without AI nothing is stood in."""

from __future__ import annotations

import json

from app.db.models import LibraryItem, Paper, PaperVisibility, User
from app.db.session import get_sessionmaker
from app.services.ai.providers import set_llm
from tests.conftest import ALICE, BOB

ABSTRACT = "Distance to the health facility was associated with lower malaria vaccine completion among caregivers."


class ChatLLM:
    model = "fake-deepseek"

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def generate_text(self, *, system, prompt, max_tokens):  # pragma: no cover - not used
        raise AssertionError("not expected")

    async def generate_json(self, *, system, prompt, schema, max_tokens):
        data = json.loads(prompt.split("<paper_data>\n", 1)[1].rsplit("\n</paper_data>", 1)[0])
        self.payloads.append(data)
        answer = (
            "Distance was associated with lower completion [E1]. Another study agrees [E9] (Smith, 2020). "
            "A cross-sectional design suits this question."
        )
        return schema.model_validate({"answer": answer, "cited": ["E1", "E9"]}), self.model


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
        assert "[E1]" in reply["content"]
        assert "[E9]" not in reply["content"] and "(Smith, 2020)" not in reply["content"]
        assert "cross-sectional design" in reply["content"]  # advice in its own words stays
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
    assert (await client.get("/api/v1/assistant/status", headers=ALICE)).json() == {"ai": False}
    conversation = (await client.post("/api/v1/assistant/conversations", headers=ALICE)).json()
    response = await client.post(
        f"/api/v1/assistant/conversations/{conversation['id']}/messages", json={"content": "Hello"}, headers=ALICE
    )
    assert response.status_code == 503 and response.json()["error"]["code"] == "AI_NOT_CONFIGURED"
    detail = (await client.get(f"/api/v1/assistant/conversations/{conversation['id']}", headers=ALICE)).json()
    assert detail["messages"] == []  # nothing stored, no stand-in reply
