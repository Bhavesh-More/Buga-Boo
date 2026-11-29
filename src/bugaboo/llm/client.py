"""The one LLM interface every stage uses, plus the record/replay wrapper.

Build plan: "Start now" (one real LLM call path, provider chosen in .env, record/replay wrapper
so judges can run with no key) and "Technical architecture" (Models: strong model for repair,
cheap model for log summaries, quarantined reader and review; all behind record and replay).
The LLM is called from three nodes only: diagnose, patch and review summary.

Replay keys are derived from the request (tier, system, prompt, max_tokens, purpose), never
from the provider or model, so a run recorded with one provider replays for a judge who has
no key at all.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

import anthropic
import openai
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bugaboo.config import LLMProvider, Mode, Settings
from bugaboo.log import get_logger

log = get_logger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
FIXTURE_VERSION = 1
PRICES_AS_OF = "2026-11-03"
# USD per million tokens (input, output), Anthropic first-party list prices as of PRICES_AS_OF.
# Models not listed are reported with ``priced=False`` and usd 0.0; budgets then rely on tokens.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# Models that accept the server-side refusal fallback (``fallbacks: "default"``).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = frozenset({"claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"})
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class Tier(StrEnum):
    STRONG = "strong"
    CHEAP = "cheap"


# Effort per tier: patch writing benefits from depth; summaries and the reader do not.
EFFORT: dict[Tier, str] = {Tier.STRONG: "high", Tier.CHEAP: "low"}


class LLMError(RuntimeError):
    """A provider call failed after the SDK's own retries."""


class LLMAuthError(LLMError):
    """Missing, invalid or unauthorised API key."""


class LLMRefusalError(LLMError):
    """The model declined (``stop_reason: refusal`` / content filter)."""


class LLMReplayMissError(LLMError):
    """Replay mode and no recorded response matches this request."""


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    tier: Tier
    system: str
    prompt: str
    max_tokens: int = 16_000
    purpose: str = ""

    def key(self) -> str:
        """Stable replay key: SHA-256 of the request's canonical JSON (provider-independent)."""
        body = {"v": FIXTURE_VERSION, **self.model_dump(mode="json")}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    input_tokens: int
    output_tokens: int
    usd: float
    priced: bool = True
    stop_reason: str = ""
    truncated: bool = False
    replayed: bool = False
    # The request's replay key, set by the client that served it (never stored in a recording).
    request_key: str = Field(default="", exclude=True)


class LLMClient(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> tuple[float, bool]:
    """(usd, priced). Unknown models cost 0.0 with ``priced=False``."""
    price = PRICES_PER_MTOK.get(model)
    if price is None and model.endswith(":free"):  # OpenRouter's free variants: listed at $0
        return 0.0, True
    if price is None:
        return 0.0, False
    usd = (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000
    return round(usd, 6), True


def _api_key(settings: Settings) -> str:
    field = {
        LLMProvider.ANTHROPIC: settings.anthropic_api_key,
        LLMProvider.OPENAI: settings.openai_api_key,
        LLMProvider.OPENROUTER: settings.openrouter_api_key,
    }[settings.llm_provider]
    if field is None:
        raise LLMAuthError(f"no API key configured for LLM_PROVIDER={settings.llm_provider.value}")
    return field.get_secret_value()


class ProviderClient:
    """Live call to the configured provider: Anthropic SDK, or the OpenAI SDK for OpenAI and
    OpenRouter (OpenAI-compatible API). SDK-level retries handle 429/5xx/connection errors."""

    def __init__(
        self,
        settings: Settings,
        *,
        anthropic_client: anthropic.AsyncAnthropic | None = None,
        openai_client: openai.AsyncOpenAI | None = None,
        timeout_s: float = 300.0,
        max_retries: int = 2,
    ) -> None:
        self.provider: LLMProvider = settings.llm_provider
        self.models = {Tier.STRONG: settings.model_strong, Tier.CHEAP: settings.model_cheap}
        self._anthropic = anthropic_client
        self._openai = openai_client
        if self.provider is LLMProvider.ANTHROPIC and self._anthropic is None:
            self._anthropic = anthropic.AsyncAnthropic(
                api_key=_api_key(settings), timeout=timeout_s, max_retries=max_retries
            )
        elif self.provider is not LLMProvider.ANTHROPIC and self._openai is None:
            base_url = OPENROUTER_BASE_URL if self.provider is LLMProvider.OPENROUTER else None
            self._openai = openai.AsyncOpenAI(
                api_key=_api_key(settings),
                base_url=base_url,
                timeout=timeout_s,
                max_retries=max_retries,
            )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = self.models[request.tier]
        if self.provider is LLMProvider.ANTHROPIC:
            return await self._complete_anthropic(request, model)
        return await self._complete_openai(request, model)

    async def _complete_anthropic(self, request: LLMRequest, model: str) -> LLMResponse:
        assert self._anthropic is not None
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": request.prompt}],
            "output_config": {"effort": EFFORT[request.tier]},
        }
        try:
            if model in FALLBACK_MODELS:
                msg: Any = await self._anthropic.beta.messages.create(
                    **kwargs, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                msg = await self._anthropic.messages.create(**kwargs)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise LLMAuthError(f"anthropic rejected the API key ({exc.status_code})") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"anthropic HTTP {exc.status_code}: {exc.message[:200]}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"anthropic unreachable: {type(exc).__name__}") from exc
        if msg.stop_reason == "refusal":
            details = getattr(msg, "stop_details", None)
            category = getattr(details, "category", None)
            raise LLMRefusalError(f"model declined (category={category})")
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        usd, priced = cost_usd(msg.model, msg.usage.input_tokens, msg.usage.output_tokens)
        return LLMResponse(
            text=text,
            model=msg.model,
            input_tokens=msg.usage.input_tokens,
            output_tokens=msg.usage.output_tokens,
            usd=usd,
            priced=priced,
            stop_reason=str(msg.stop_reason or ""),
            truncated=msg.stop_reason == "max_tokens",
        )

    async def _complete_openai(self, request: LLMRequest, model: str) -> LLMResponse:
        assert self._openai is not None
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.prompt},
        ]
        create = self._openai.chat.completions.create
        try:
            if self.provider is LLMProvider.OPENROUTER:
                resp = await create(
                    model=model,
                    messages=messages,
                    max_tokens=request.max_tokens,
                )
            else:
                resp = await create(
                    model=model,
                    messages=messages,
                    max_completion_tokens=request.max_tokens,
                )
        except (openai.AuthenticationError, openai.PermissionDeniedError) as exc:
            raise LLMAuthError(
                f"{self.provider.value} rejected the API key ({exc.status_code})"
            ) from exc
        except openai.APIStatusError as exc:
            raise LLMError(f"{self.provider.value} HTTP {exc.status_code}") from exc
        except openai.APIConnectionError as exc:
            raise LLMError(f"{self.provider.value} unreachable: {type(exc).__name__}") from exc
        if not resp.choices:
            raise LLMError(f"{self.provider.value} returned no choices")
        choice = resp.choices[0]
        if choice.finish_reason == "content_filter" or getattr(choice.message, "refusal", None):
            raise LLMRefusalError("model declined (content filter)")
        usage = resp.usage
        tokens_in = usage.prompt_tokens if usage else 0
        tokens_out = usage.completion_tokens if usage else 0
        usd, priced = cost_usd(resp.model, tokens_in, tokens_out)
        return LLMResponse(
            text=choice.message.content or "",
            model=resp.model,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            usd=usd,
            priced=priced,
            stop_reason=str(choice.finish_reason),
            truncated=choice.finish_reason == "length",
        )


class Fixture(BaseModel):
    """One recorded request/response pair, committed under ``traces/llm-fixtures/``."""

    version: int = FIXTURE_VERSION
    key: str
    recorded_at: datetime
    request: LLMRequest
    response: LLMResponse


def fixture_path(fixtures_dir: Path, request: LLMRequest) -> Path:
    slug = _SLUG_RE.sub("-", request.purpose.lower()).strip("-")[:40] or "llm"
    return fixtures_dir / f"{slug}-{request.key()[:32]}.json"


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file and rename, so a replay never reads a half-written fixture."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    Path(tmp).replace(path)


class RecordingClient:
    """Wraps a live client and writes each request/response pair to the fixtures dir."""

    def __init__(self, inner: LLMClient, fixtures_dir: Path) -> None:
        self.inner = inner
        self.fixtures_dir = fixtures_dir

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = await self.inner.complete(request)
        fixture = Fixture(
            key=request.key(), recorded_at=datetime.now(UTC), request=request, response=response
        )
        path = fixture_path(self.fixtures_dir, request)
        try:
            await asyncio.to_thread(_write_atomic, path, fixture.model_dump_json(indent=2) + "\n")
        except OSError as exc:
            log.warning("llm.record_failed", path=str(path), error=str(exc))
        log.info(
            "llm.call",
            purpose=request.purpose,
            model=response.model,
            tokens_in=response.input_tokens,
            tokens_out=response.output_tokens,
            usd=response.usd,
        )
        return response.model_copy(update={"request_key": request.key()})


class ReplayClient:
    """Serves recorded responses keyed by request hash. Needs no API key, costs $0."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir

    async def complete(self, request: LLMRequest) -> LLMResponse:
        path = fixture_path(self.fixtures_dir, request)
        try:
            raw = await asyncio.to_thread(path.read_text, encoding="utf-8")
            fixture = Fixture.model_validate_json(raw)
        except FileNotFoundError as exc:
            raise LLMReplayMissError(
                f"no recorded response for purpose={request.purpose!r} ({path.name}); "
                "record it once with BB_MODE=live"
            ) from exc
        except (OSError, ValidationError) as exc:
            raise LLMReplayMissError(f"unreadable fixture {path.name}: {exc}") from exc
        if fixture.key != request.key():
            raise LLMReplayMissError(f"fixture {path.name} does not match this request")
        log.info("llm.replay", purpose=request.purpose, fixture=path.name)
        return fixture.response.model_copy(
            update={"replayed": True, "usd": 0.0, "request_key": request.key()}
        )


def build_client(settings: Settings) -> LLMClient:
    """Replay mode never constructs a provider client, so no key is read."""
    if settings.bb_mode is Mode.REPLAY:
        return ReplayClient(settings.llm_fixtures_dir)
    return RecordingClient(ProviderClient(settings), settings.llm_fixtures_dir)
