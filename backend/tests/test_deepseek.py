"""DeepSeek, the provider for every AI feature (owner decision, December 2026). Its API (checked December 2026):
OpenAI-format chat completions, thinking on by default, JSON mode without a strict schema. These tests use a mocked
endpoint only; no key is used and nothing leaves the machine."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import BaseModel

from app.config import get_settings
from app.errors import AIOutputInvalid, AIRefused, UpstreamError
from app.services.ai.providers import DeepSeekLLM, get_llm, get_reasoning_llm

URL = "https://api.deepseek.com/chat/completions"


class Answer(BaseModel):
    title: str
    objectives: list[str]


def reply(content: str, finish: str = "stop", reasoning: str = "private chain of thought") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "deepseek-flash",
            "choices": [{"finish_reason": finish, "message": {"content": content, "reasoning_content": reasoning}}],
        },
    )


async def test_text_request_shape_and_reasoning_is_never_returned():
    llm = DeepSeekLLM("test-key", "", "high", thinking=True)
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=reply("Hello."))
        result = await llm.generate_text(system="Be brief.", prompt="Hi", max_tokens=100)
    assert result.text == "Hello." and result.model == "deepseek-flash"
    sent = json.loads(route.calls[0].request.content)
    assert route.calls[0].request.headers["Authorization"] == "Bearer test-key"
    assert sent["model"] == "deepseek-flash"  # the default model
    assert sent["thinking"] == {"type": "enabled"} and sent["reasoning_effort"] == "high"
    assert "response_format" not in sent
    assert "private chain of thought" not in result.text


async def test_json_mode_sends_the_schema_and_validates_the_answer():
    llm = DeepSeekLLM("k", "deepseek-v4-pro", "medium", thinking=False)
    good = json.dumps({"title": "A study", "objectives": ["To assess", "To compare"]})
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=reply(good))
        answer, _ = await llm.generate_json(system="Plan.", prompt="Topic", schema=Answer, max_tokens=500)
    assert answer.objectives == ["To assess", "To compare"]
    sent = json.loads(route.calls[0].request.content)
    assert sent["response_format"] == {"type": "json_object"}
    assert sent["thinking"] == {"type": "disabled"} and "reasoning_effort" not in sent
    system = sent["messages"][0]["content"]
    assert "json" in system.lower() and '"objectives"' in system  # DeepSeek's JSON mode needs both


async def test_a_blank_answer_is_asked_for_once_more():
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    good = json.dumps({"title": "T", "objectives": []})
    with respx.mock() as router:
        route = router.post(URL).mock(side_effect=[reply("   "), reply(good)])  # DeepSeek can return spaces only
        answer, _ = await llm.generate_json(system="s", prompt="p", schema=Answer, max_tokens=100)
    assert answer.title == "T" and route.call_count == 2


async def test_two_invalid_answers_are_discarded_never_guessed():
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    with respx.mock() as router:
        router.post(URL).mock(side_effect=[reply('{"title": 1}'), reply("not json")])
        with pytest.raises(AIOutputInvalid):
            await llm.generate_json(system="s", prompt="p", schema=Answer, max_tokens=100)


@pytest.mark.parametrize(
    ("finish", "error"),
    [("length", AIOutputInvalid), ("content_filter", AIRefused), ("insufficient_system_resource", UpstreamError)],
)
async def test_cut_off_filtered_and_overloaded_answers_are_refused(finish, error):
    llm = DeepSeekLLM("k", "", "low", thinking=True)
    with respx.mock() as router:
        router.post(URL).mock(return_value=reply("partial", finish=finish))
        with pytest.raises(error):
            await llm.generate_text(system="s", prompt="p", max_tokens=10)


def test_deepseek_is_selected_only_with_its_key_and_the_reasoning_model_is_optional(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    assert not settings.ai_enabled  # no key, no AI: features say AI_NOT_CONFIGURED
    monkeypatch.setattr(settings, "deepseek_api_key", "k")
    monkeypatch.setattr(settings, "ai_model", "")
    assert settings.ai_enabled
    everyday = get_llm()
    assert isinstance(everyday, DeepSeekLLM) and everyday.model == "deepseek-flash"
    assert get_reasoning_llm().model == "deepseek-flash"  # no reasoning model set: the everyday one
    monkeypatch.setattr(settings, "ai_reasoning_model", "deepseek-v4-pro")
    assert get_reasoning_llm().model == "deepseek-v4-pro"


def test_the_deepseek_key_may_only_come_from_secret_manager():
    import importlib.util
    import sys
    from pathlib import Path

    path = Path(__file__).parents[2] / "deploy" / "release_checks.py"
    spec = importlib.util.spec_from_file_location("release_checks_deepseek", path)
    assert spec and spec.loader
    checks = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = checks
    spec.loader.exec_module(checks)
    assert "DEEPSEEK_API_KEY" in checks.CREDENTIAL_SETTINGS
    assert {"DEEPSEEK_API_KEY", "AI_REASONING_MODEL", "DEEPSEEK_THINKING"} <= checks.ALLOWED_SETTINGS
    assert checks.flag_problems("--update-env-vars=DEEPSEEK_API_KEY=plain-text-key")  # refused as a plain value
    assert not checks.flag_problems("--update-secrets=DEEPSEEK_API_KEY=deepseek-api-key:latest")
