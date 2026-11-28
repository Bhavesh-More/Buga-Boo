"""The one LLM interface every stage uses, plus the record/replay wrapper.

Build plan: "Technical architecture" (Models: strong model for repair, cheap model for log
summaries, quarantined reader and review; all behind a record and replay wrapper).
The LLM is called from three nodes only: diagnose, patch and review summary.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from bugaboo.config import LLMProvider, Mode, Settings


class Tier(StrEnum):
    STRONG = "strong"
    CHEAP = "cheap"


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    tier: Tier
    system: str
    prompt: str
    max_tokens: int = 16_000
    purpose: str = ""


class LLMResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    input_tokens: int
    output_tokens: int
    usd: float
    replayed: bool = False


class LLMClient(Protocol):
    async def complete(self, request: LLMRequest) -> LLMResponse: ...


class ProviderClient:
    """Live call to the configured provider (Anthropic SDK, or OpenAI SDK for OpenAI/OpenRouter)."""

    def __init__(self, settings: Settings) -> None:
        self.provider: LLMProvider = settings.llm_provider
        self.models = {Tier.STRONG: settings.model_strong, Tier.CHEAP: settings.model_cheap}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError("TODO(C06)")


class RecordingClient:
    """Wraps a live client and writes each request/response pair to the fixtures dir."""

    def __init__(self, inner: LLMClient, fixtures_dir: Path) -> None:
        self.inner = inner
        self.fixtures_dir = fixtures_dir

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError("TODO(C06)")


class ReplayClient:
    """Serves recorded responses keyed by request hash. Needs no API key, costs $0."""

    def __init__(self, fixtures_dir: Path) -> None:
        self.fixtures_dir = fixtures_dir

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError("TODO(C06)")


def build_client(settings: Settings) -> LLMClient:
    """Replay mode never constructs a provider client, so no key is read."""
    if settings.bb_mode is Mode.REPLAY:
        return ReplayClient(settings.llm_fixtures_dir)
    return RecordingClient(ProviderClient(settings), settings.llm_fixtures_dir)
