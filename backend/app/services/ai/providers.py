"""LLM + embedding provider adapters behind one small interface.

- Anthropic: official `anthropic` SDK, Claude Opus 5.5 by default, structured JSON output via
  `output_config.format`, server-side refusal fallback enabled (`fallbacks="default"`).
- OpenAI / Gemini: their public REST APIs over httpx. These require AI_MODEL / EMBEDDING_MODEL to be set
  explicitly (no guessed defaults).
- DeepSeek (owner decision, December 2026: every AI feature): its OpenAI-format REST API over httpx,
  `deepseek-flash` by default. It has JSON mode but no strict schema, so the schema goes in the system prompt
  and every answer is validated, with one retry for a blank or invalid answer.

Nothing here fabricates output: if no provider is configured, callers get AINotConfigured (HTTP 503).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

import anthropic
import httpx
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.errors import (
    AINotConfigured,
    AIOutputInvalid,
    AIRefused,
    AIUnavailable,
    BudgetExceeded,
    RateLimited,
    UpstreamError,
)

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"
OPENAI_DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"  # native 1536 dimensions


@dataclass
class LLMResult:
    text: str
    model: str


@dataclass
class Meter:
    """Model use inside one background step: a ceiling on logical calls and an absolute deadline (audit RG09), and
    the usage the provider reports (DeepSeek returns token counts with every answer). Set with `metering()`; the
    generator checks `admit()` before each call, and the provider shortens its timeouts to the time left."""

    max_calls: int | None = None
    deadline: float | None = None  # time.monotonic()
    calls: int = 0
    http_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    reasons: list[str] = field(default_factory=list)
    # Set by a background step: called before every repeated request (a retry), so a step that may no longer run
    # sends nothing more (release audit PA11).
    before_retry: Callable[[], Awaitable[None]] | None = None

    def seconds_left(self) -> float | None:
        return None if self.deadline is None else self.deadline - time.monotonic()

    def admit(self) -> None:
        left = self.seconds_left()
        if left is not None and left <= 1:
            raise BudgetExceeded("This step ran out of time before it finished. Nothing was changed.")
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise BudgetExceeded("This step reached its limit of AI requests before it finished. Nothing was changed.")
        self.calls += 1

    def usage(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "http_calls": self.http_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
        }


_meter: ContextVar[Meter | None] = ContextVar("ai_meter", default=None)


def current_meter() -> Meter | None:
    return _meter.get()


@contextmanager
def metering(meter: Meter) -> Iterator[Meter]:
    token = _meter.set(meter)
    try:
        yield meter
    finally:
        _meter.reset(token)


def record_usage(usage: Any) -> None:
    """Add a provider's reported token usage to the current step's meter (ignored outside a step)."""
    meter = _meter.get()
    if meter is None or not isinstance(usage, dict):
        return

    def number(value: Any) -> int:
        return value if isinstance(value, int) and value >= 0 else 0

    meter.prompt_tokens += number(usage.get("prompt_tokens"))
    meter.completion_tokens += number(usage.get("completion_tokens"))
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        meter.reasoning_tokens += number(details.get("reasoning_tokens"))


class LLM(Protocol):
    model: str

    async def generate_text(self, *, system: str, prompt: str, max_tokens: int) -> LLMResult: ...

    async def generate_json(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, str]: ...


def _strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """JSON schema with additionalProperties=false everywhere and every property required (structured-output rules)."""
    raw = schema.model_json_schema()

    def fix(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            node.pop("default", None)
            node.pop("title", None)
            for value in node.values():
                fix(value)
        elif isinstance(node, list):
            for value in node:
                fix(value)

    fix(raw)
    return raw


def _parse[M: BaseModel](schema: type[M], text: str) -> M:
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        raise AIOutputInvalid("The AI response did not match the expected structure and was discarded.") from exc


# ------------------------------------------------------------------------------------------------ Anthropic
class AnthropicLLM:
    def __init__(self, api_key: str, model: str, effort: str) -> None:
        self.model = model or ANTHROPIC_DEFAULT_MODEL
        self.effort = effort
        self._client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=2, timeout=120.0)

    async def _create(self, *, system: str, prompt: str, max_tokens: int, fmt: dict[str, Any] | None) -> Any:
        output_config: dict[str, Any] = {"effort": self.effort}
        if fmt is not None:
            output_config["format"] = fmt
        # Built as plain data and passed by keyword: the SDK's TypedDict overloads cannot narrow these dicts.
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": output_config,
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        try:
            response = await self._client.beta.messages.create(**request)
        except anthropic.RateLimitError as exc:
            raise RateLimited(
                "The AI provider is rate limiting requests. Please retry shortly.", retry_after=20
            ) from exc
        except anthropic.AuthenticationError as exc:
            raise UpstreamError("The configured Anthropic API key was rejected.") from exc
        except anthropic.BadRequestError as exc:
            log.error("anthropic.bad_request", extra={"error": str(exc)[:500]})
            raise UpstreamError("The AI provider rejected the request.") from exc
        except anthropic.APIStatusError as exc:
            raise UpstreamError(f"The AI provider returned an error (HTTP {exc.status_code}).") from exc
        except anthropic.APIConnectionError as exc:
            raise UpstreamError("Could not reach the AI provider.") from exc
        if response.stop_reason == "refusal":
            raise AIRefused("The AI model declined to answer this request.")
        if response.stop_reason == "max_tokens":
            raise AIOutputInvalid("The AI response was cut off before it finished; it was discarded.")
        text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
        return text, getattr(response, "model", self.model)

    async def generate_text(self, *, system: str, prompt: str, max_tokens: int) -> LLMResult:
        text, model = await self._create(system=system, prompt=prompt, max_tokens=max_tokens, fmt=None)
        return LLMResult(text=text.strip(), model=model)

    async def generate_json(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, str]:
        fmt = {"type": "json_schema", "schema": _strict_schema(schema)}
        text, model = await self._create(system=system, prompt=prompt, max_tokens=max_tokens, fmt=fmt)
        return _parse(schema, text), model


async def _post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> Any:
    """POST to a model provider over plain HTTP. Every failure leaves as an application error (Deep Research audit
    F06): transport problems as UpstreamError, refusals of service as RateLimited/UpstreamError, and a body that is
    not JSON as AIOutputInvalid. Nothing provider-specific escapes to callers."""
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise UpstreamError("Could not reach the AI provider.") from exc
    if response.status_code == 429:
        raise RateLimited("The AI provider is rate limiting requests. Please retry shortly.", retry_after=20)
    if response.status_code >= 400:
        raise UpstreamError(f"The AI provider returned an error (HTTP {response.status_code}).")
    try:
        return response.json()
    except ValueError as exc:
        raise AIOutputInvalid("The AI provider sent an unreadable response; it was discarded.") from exc


def _malformed(exc: Exception) -> AIOutputInvalid:
    log.warning("ai.malformed_response", extra={"error": type(exc).__name__})
    return AIOutputInvalid("The AI provider sent a response in an unexpected shape; it was discarded.")


# --------------------------------------------------------------------------------------------------- OpenAI
class OpenAILLM:
    url = "https://api.openai.com/v1/chat/completions"

    def __init__(self, api_key: str, model: str) -> None:
        if not model:
            raise AINotConfigured("AI_MODEL must be set when AI_PROVIDER=openai.")
        self.model = model
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        data = await _post_json(self.url, body, self._headers)
        try:
            choice = data["choices"][0]
            refusal = choice["message"].get("refusal")
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise _malformed(exc) from exc
        if finish == "length":
            raise AIOutputInvalid("The AI response was cut off before it finished; it was discarded.")
        if refusal:
            raise AIRefused("The AI model declined to answer this request.")
        return data

    async def generate_text(self, *, system: str, prompt: str, max_tokens: int) -> LLMResult:
        data = await self._post(
            {
                "model": self.model,
                "max_completion_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            }
        )
        try:
            text = (data["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise _malformed(exc) from exc
        return LLMResult(text=text, model=data.get("model", self.model))

    async def generate_json(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, str]:
        data = await self._post(
            {
                "model": self.model,
                "max_completion_tokens": max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": schema.__name__, "strict": True, "schema": _strict_schema(schema)},
                },
            }
        )
        try:
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise _malformed(exc) from exc
        return _parse(schema, content), data.get("model", self.model)


# --------------------------------------------------------------------------------------------------- Gemini
class GeminiLLM:
    def __init__(self, api_key: str, model: str) -> None:
        if not model:
            raise AINotConfigured("AI_MODEL must be set when AI_PROVIDER=gemini.")
        self.model = model
        self._key = api_key

    async def _generate(self, system: str, prompt: str, max_tokens: int, schema: dict[str, Any] | None) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        config: dict[str, Any] = {"maxOutputTokens": max_tokens}
        if schema is not None:
            config.update({"responseMimeType": "application/json", "responseJsonSchema": schema})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        data = await _post_json(url, body, {"x-goog-api-key": self._key})
        try:
            candidates = data.get("candidates") or []
            if not candidates:
                raise AIRefused("The AI model declined to answer this request.")
            candidate = candidates[0]
            finish = candidate.get("finishReason")
            text = "".join(p.get("text", "") for p in (candidate.get("content") or {}).get("parts", []))
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise _malformed(exc) from exc
        if finish == "MAX_TOKENS":
            raise AIOutputInvalid("The AI response was cut off before it finished; it was discarded.")
        if finish in {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"}:
            raise AIRefused("The AI model declined to answer this request.")
        return text

    async def generate_text(self, *, system: str, prompt: str, max_tokens: int) -> LLMResult:
        return LLMResult(text=(await self._generate(system, prompt, max_tokens, None)).strip(), model=self.model)

    async def generate_json(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, str]:
        text = await self._generate(system, prompt, max_tokens, _strict_schema(schema))
        return _parse(schema, text), self.model


# ------------------------------------------------------------------------------------------------- DeepSeek
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"
DEEPSEEK_INTERACTIVE_SECONDS = 240.0  # a request someone is waiting for (the Deep research route's own budget)
DEEPSEEK_JOB_SECONDS = 600.0  # one call inside a background step, never beyond the step's own deadline
DEEPSEEK_TRANSIENT_RETRIES = 2  # 429, 5xx and transport failures only, with backoff
DEEPSEEK_MAX_BACKOFF = 10.0
DEEPSEEK_FINISHED = "stop"
_DEEPSEEK_UNAVAILABLE = "AI is temporarily unavailable. Please try again later."
_DEEPSEEK_CAUSES = {401: "key rejected", 403: "key rejected", 402: "insufficient balance"}


class _DeepSeekPool:
    """One pooled HTTP client and one concurrency limit per event loop (asyncio objects belong to their loop)."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client: httpx.AsyncClient | None = None
        self.slots: asyncio.Semaphore | None = None

    def get(self) -> tuple[httpx.AsyncClient, asyncio.Semaphore]:
        loop = asyncio.get_running_loop()
        if self.loop is not loop or self.client is None or self.slots is None or self.client.is_closed:
            limit = max(1, get_settings().deepseek_max_concurrency)
            self.loop = loop
            self.client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=limit, max_keepalive_connections=limit),
                timeout=httpx.Timeout(DEEPSEEK_JOB_SECONDS, connect=15.0),
            )
            self.slots = asyncio.Semaphore(limit)
        return self.client, self.slots


_deepseek_pool = _DeepSeekPool()


def _retry_after(response: httpx.Response, attempt: int) -> float:
    try:
        stated = float(response.headers.get("retry-after", ""))
    except ValueError:
        stated = 0.0
    return min(DEEPSEEK_MAX_BACKOFF, max(stated, 2.0**attempt))


def _missing_fields(value: Any, node: dict[str, Any], defs: dict[str, Any], path: str = "") -> list[str]:
    """Required properties absent from a JSON answer, anywhere in it (Pydantic would fill them from defaults)."""
    if "$ref" in node:
        node = defs.get(str(node["$ref"]).rsplit("/", 1)[-1], {})
    if "anyOf" in node:
        options = [o for o in node["anyOf"] if o.get("type") != "null"]
        return _missing_fields(value, options[0], defs, path) if value is not None and len(options) == 1 else []
    out: list[str] = []
    if node.get("type") == "object" and isinstance(value, dict):
        out += [f"{path}.{key}" for key in node.get("required", []) if key not in value]
        for key, sub in node.get("properties", {}).items():
            if key in value and isinstance(sub, dict):
                out += _missing_fields(value[key], sub, defs, f"{path}.{key}")
    elif node.get("type") == "array" and isinstance(value, list) and isinstance(node.get("items"), dict):
        for index, item in enumerate(value):
            out += _missing_fields(item, node["items"], defs, f"{path}[{index}]")
    return out


class DeepSeekLLM:
    """DeepSeek's chat completions (api-docs.deepseek.com, checked December 2026): OpenAI format, thinking on by
    default with `reasoning_effort`, the reasoning in `reasoning_content` (never kept), JSON via
    `response_format: json_object` with the shape described in the prompt.

    Failures are typed (audit RG10): a wrong key, an empty balance or a rejected request fail at once as
    AIUnavailable (the cause is logged for the operator, never shown); 429, 5xx and transport failures are retried at
    most twice with backoff, then leave as RateLimited/UpstreamError. Every call has an absolute deadline: the
    interactive budget, or what is left of a background step's own (`Meter`). Responses are checked field by field
    (RG11): an empty text, an unexpected finish or a JSON answer missing a required field is never accepted; a blank
    or invalid JSON answer is asked for once more, then discarded (AIOutputInvalid). Nothing is repaired by guessing."""

    url = "https://api.deepseek.com/chat/completions"

    def __init__(self, api_key: str, model: str, effort: str, thinking: bool) -> None:
        self.model = model or DEEPSEEK_DEFAULT_MODEL
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._effort = effort
        self._thinking = thinking

    def _body(self, system: str, prompt: str, max_tokens: int, json_mode: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "thinking": {"type": "enabled" if self._thinking else "disabled"},
        }
        if self._thinking:
            body["reasoning_effort"] = self._effort
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    async def _request(self, body: dict[str, Any]) -> Any:
        meter = current_meter()
        budget = DEEPSEEK_JOB_SECONDS if meter is not None else DEEPSEEK_INTERACTIVE_SECONDS
        if meter is not None and (left := meter.seconds_left()) is not None:
            budget = min(budget, left)
        if budget <= 1:
            raise BudgetExceeded("This step ran out of time before it finished. Nothing was changed.")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        client, slots = _deepseek_pool.get()
        for attempt in range(DEEPSEEK_TRANSIENT_RETRIES + 1):
            last = attempt == DEEPSEEK_TRANSIENT_RETRIES
            if attempt and meter is not None and meter.before_retry is not None:
                await meter.before_retry()  # a step that may no longer run sends nothing more (PA11)
            try:
                # The deadline covers waiting for a connection slot too (re-audit S09). A request is counted when it
                # is sent, whatever comes back: one that times out may still be billed (S07).
                async with asyncio.timeout_at(deadline), slots:
                    if meter is not None:
                        meter.http_calls += 1
                    response = await client.post(self.url, json=body, headers=self._headers)
            except TimeoutError as exc:
                raise UpstreamError("The AI provider took too long to answer.") from exc
            except httpx.HTTPError as exc:
                if last:
                    raise UpstreamError("Could not reach the AI provider.") from exc
                await asyncio.sleep(min(2.0**attempt, max(0.0, deadline - loop.time())))
                continue
            status = response.status_code
            if status in (401, 402, 403, 400, 422):
                cause = _DEEPSEEK_CAUSES.get(status, "request rejected")
                log.error("deepseek.unavailable", extra={"status": status, "cause": cause})
                raise AIUnavailable(_DEEPSEEK_UNAVAILABLE)
            if status == 429 or status >= 500:
                if last:
                    if status == 429:
                        raise RateLimited("The AI provider is busy. Please retry shortly.", retry_after=30)
                    raise UpstreamError("The AI provider is having problems. Please retry shortly.")
                await asyncio.sleep(min(_retry_after(response, attempt), max(0.0, deadline - loop.time())))
                continue
            if status >= 400:
                log.error("deepseek.unexpected_status", extra={"status": status})
                raise UpstreamError("The AI provider returned an error.")
            try:
                return response.json()
            except ValueError as exc:
                raise AIOutputInvalid("The AI provider sent an unreadable response; it was discarded.") from exc
        raise UpstreamError("Could not reach the AI provider.")  # pragma: no cover - the loop always returns or raises

    async def _complete(self, body: dict[str, Any]) -> tuple[str, str]:
        data = await self._request(body)
        if not isinstance(data, dict):
            raise _malformed(TypeError("body"))
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        # What the provider reports it used is recorded before the answer is judged: a discarded answer is still
        # billed (re-audit S07).
        record_usage(data.get("usage"))
        if not isinstance(choice, dict) or not isinstance(message, dict):
            raise _malformed(TypeError("choices"))
        content = message.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise _malformed(TypeError("content"))
        finish = choice.get("finish_reason")
        if finish == "length":
            raise AIOutputInvalid("The AI response was cut off before it finished; it was discarded.")
        if finish == "content_filter":
            raise AIRefused("The AI model declined to answer this request.")
        if finish == "insufficient_system_resource":
            raise UpstreamError("The AI provider is overloaded. Please retry shortly.")
        if finish != DEEPSEEK_FINISHED:
            raise _malformed(ValueError("finish_reason"))
        model = data.get("model")
        return content, model if isinstance(model, str) and model else self.model

    async def generate_text(self, *, system: str, prompt: str, max_tokens: int) -> LLMResult:
        text, model = await self._complete(self._body(system, prompt, max_tokens, json_mode=False))
        if not text.strip():
            raise AIOutputInvalid("The AI returned an empty answer; nothing was used.")
        return LLMResult(text=text.strip(), model=model)

    async def generate_json(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, str]:
        shape = _strict_schema(schema)
        guided = (
            f"{system}\n\nAnswer with one JSON object only (json), no other text. It must match this JSON schema "
            f"exactly: every property present, no others.\n{json.dumps(shape, separators=(',', ':'))}"
        )
        body = self._body(guided, prompt, max_tokens, json_mode=True)
        defs = shape.get("$defs", {})
        for attempt in range(2):
            if attempt and (meter := current_meter()) is not None and meter.before_retry is not None:
                await meter.before_retry()
            content, model = await self._complete(body)
            if not content.strip():
                log.warning("deepseek.blank_json", extra={"attempt": attempt})
                continue
            try:
                value = json.loads(content)
            except ValueError:
                log.warning("deepseek.invalid_json", extra={"attempt": attempt})
                continue
            missing = _missing_fields(value, shape, defs)
            if missing:
                log.warning("deepseek.incomplete_json", extra={"attempt": attempt, "missing": missing[:5]})
                continue
            try:
                return schema.model_validate_json(content, strict=True), model
            except ValidationError:
                log.warning("deepseek.schema_mismatch", extra={"attempt": attempt})
        raise AIOutputInvalid("The AI response did not match the expected structure and was discarded.")


# --------------------------------------------------------------------------------------------- factories
_llm_override: LLM | None = None


def set_llm(llm: LLM | None) -> None:
    """Test hook (never used in production code paths)."""
    global _llm_override
    _llm_override = llm


def llm_available() -> bool:
    """Whether get_llm() would return a model (a configured provider, or the test hook)."""
    return _llm_override is not None or get_settings().ai_enabled


def get_llm(feature: str = "This feature") -> LLM:
    if _llm_override is not None:
        return _llm_override
    s = get_settings()
    if not s.ai_enabled:
        raise AINotConfigured(feature)
    if s.ai_provider == "anthropic":
        return AnthropicLLM(s.anthropic_api_key, s.ai_model, s.ai_effort)
    if s.ai_provider == "openai":
        return OpenAILLM(s.openai_api_key, s.ai_model)
    if s.ai_provider == "deepseek":
        return DeepSeekLLM(s.deepseek_api_key, s.ai_model, s.ai_effort, s.deepseek_thinking)
    return GeminiLLM(s.gemini_api_key, s.ai_model)


def get_reasoning_llm(feature: str = "This feature") -> LLM:
    """The model for planning and review. With DeepSeek and AI_REASONING_MODEL set (e.g. deepseek-v4-pro), that
    model; otherwise the everyday one (get_llm)."""
    if _llm_override is not None:
        return _llm_override
    s = get_settings()
    if s.ai_enabled and s.ai_provider == "deepseek" and s.ai_reasoning_model:
        return DeepSeekLLM(s.deepseek_api_key, s.ai_reasoning_model, s.ai_effort, s.deepseek_thinking)
    return get_llm(feature)


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str], *, task: str) -> list[list[float]]: ...


class OpenAIEmbedder:
    def __init__(self, api_key: str, model: str, dimensions: int) -> None:
        self.model = model or OPENAI_DEFAULT_EMBEDDING_MODEL
        self.dimensions = dimensions
        self._headers = {"Authorization": f"Bearer {api_key}"}

    async def embed(self, texts: list[str], *, task: str) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.openai.com/v1/embeddings",
                headers=self._headers,
                json={"model": self.model, "input": texts, "dimensions": self.dimensions},
            )
        if response.status_code >= 400:
            raise UpstreamError(f"Embedding provider error (HTTP {response.status_code}).")
        return [row["embedding"] for row in sorted(response.json()["data"], key=lambda r: r["index"])]


class GeminiEmbedder:
    def __init__(self, api_key: str, model: str, dimensions: int) -> None:
        if not model:
            raise AINotConfigured("EMBEDDING_MODEL must be set when EMBEDDING_PROVIDER=gemini.")
        self.model = model
        self.dimensions = dimensions
        self._key = api_key

    async def embed(self, texts: list[str], *, task: str) -> list[list[float]]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents"
        task_type = "RETRIEVAL_QUERY" if task == "query" else "RETRIEVAL_DOCUMENT"
        body = {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": t}]},
                    "taskType": task_type,
                    "outputDimensionality": self.dimensions,
                }
                for t in texts
            ]
        }
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(url, json=body, headers={"x-goog-api-key": self._key})
        if response.status_code >= 400:
            raise UpstreamError(f"Embedding provider error (HTTP {response.status_code}).")
        return [e["values"] for e in response.json()["embeddings"]]


_embedder_override: Embedder | None = None


def set_embedder(embedder: Embedder | None) -> None:
    global _embedder_override
    _embedder_override = embedder


def get_embedder() -> Embedder | None:
    if _embedder_override is not None:
        return _embedder_override
    s = get_settings()
    if not s.embeddings_enabled:
        return None
    if s.embedding_provider == "openai":
        return OpenAIEmbedder(s.openai_api_key, s.embedding_model, s.embedding_dimensions)
    return GeminiEmbedder(s.gemini_api_key, s.embedding_model, s.embedding_dimensions)


def dumps_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
