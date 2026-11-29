"""The ``DecisionProvider`` interface and the answer types the pipeline sees.

A provider never raises for decider problems: it returns ``error=<FallbackReason>`` and the
pipeline keeps the rules' caution (D-001).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from bugaboo.decider.schema import DecideRequest, InjectionRequest, SegmentScore, TypedAnswer


class FallbackReason(StrEnum):
    DISABLED = "disabled"  # DECIDER=off
    UNAVAILABLE = "unavailable"  # health probe failed / connection refused after one retry
    TIMEOUT = "timeout"
    MALFORMED = "malformed"  # bad JSON, schema error, oversized, invalid numbers or labels
    HTTP_ERROR = "http_error"  # non-200


class DecisionAnswer(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: Literal["rules", "local", "fake"]
    model_version: str | None = None
    answers: dict[str, TypedAnswer] = Field(default_factory=dict)
    raw_ref: str | None = None  # "sha256:<hex>" of the raw response bytes
    latency_ms: int = 0
    error: str | None = None  # None = valid; else a FallbackReason value


class InjectionAnswer(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: Literal["rules", "local", "fake"]
    model_version: str | None = None
    scores: tuple[SegmentScore, ...] = ()
    raw_ref: str | None = None
    latency_ms: int = 0
    error: str | None = None


class DecisionProvider(Protocol):
    name: str

    async def decide(self, request: DecideRequest) -> DecisionAnswer: ...

    async def score_injection(self, request: InjectionRequest) -> InjectionAnswer: ...
