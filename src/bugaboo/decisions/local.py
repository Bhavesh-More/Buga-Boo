"""``LocalDecider``: the worker's HTTP client for the decider service.

It never raises for decider problems. Every failure (down, slow, non-200, oversized, bad JSON,
unknown labels, probabilities that do not add up, extra fields) becomes ``error=<reason>`` and
the pipeline keeps the rules' caution (D-001). Responses are validated against the request
before anyone looks at the numbers.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from bugaboo.config import Settings
from bugaboo.decider.schema import (
    MAX_RESPONSE_BYTES,
    ChoiceAnswer,
    DecideRequest,
    DecideResponse,
    Health,
    InjectionRequest,
    InjectionResponse,
    NoulAnswer,
    Question,
    ScoreAnswer,
)
from bugaboo.decisions.provider import DecisionAnswer, FallbackReason, InjectionAnswer
from bugaboo.log import get_logger

INJECTION_TIMEOUT_FACTOR = 3
HEALTH_RETRY_S = 30.0
HEALTH_BUDGET_S = 1.0  # the probe never costs more than this on top of a call's own budget
PROB_SUM_TOLERANCE = 0.01
CONFIDENCE_TOLERANCE = 1e-6

log = get_logger("bugaboo.decisions")

_MALFORMED = FallbackReason.MALFORMED.value


def _finite(*values: float) -> bool:
    return all(math.isfinite(v) for v in values)


def _probabilities_ok(probs: dict[str, float], labels: list[str], confidence: float) -> bool:
    if sorted(probs) != sorted(labels) or not _finite(*probs.values(), confidence):
        return False
    if any(not 0.0 <= p <= 1.0 for p in probs.values()):
        return False
    if abs(sum(probs.values()) - 1.0) > PROB_SUM_TOLERANCE:
        return False
    return abs(confidence - max(probs.values())) <= CONFIDENCE_TOLERANCE


def _choice_ok(answer: ChoiceAnswer, labels: list[str]) -> bool:
    if not _probabilities_ok(answer.probabilities, labels, answer.confidence):
        return False
    top = max(answer.probabilities.values())
    return answer.choice in labels and answer.probabilities[answer.choice] >= top - 1e-9


def _score_ok(answer: ScoreAnswer, labels: list[str], hypotheses: dict[str, str]) -> bool:
    if not _probabilities_ok(answer.probabilities, labels, answer.confidence):
        return False
    in_range = _finite(answer.score) and 0.0 <= answer.score <= len(labels) - 1
    return in_range and answer.legend == hypotheses


def _answer_ok(q: Question, answer: NoulAnswer | ChoiceAnswer | ScoreAnswer) -> bool:
    labels = list(q.hypotheses)
    if answer.type != q.type:
        return False
    if isinstance(answer, NoulAnswer):
        return _finite(answer.noul)
    if isinstance(answer, ChoiceAnswer):
        return _choice_ok(answer, labels)
    return _score_ok(answer, labels, q.hypotheses)


def validate_decide(request: DecideRequest, response: DecideResponse) -> str | None:
    """``"malformed"`` if the response does not answer exactly this request, else None."""
    questions = {q.id: q for q in request.questions}
    if set(response.answers) != set(questions):
        return _MALFORMED
    if all(_answer_ok(questions[qid], a) for qid, a in response.answers.items()):
        return None
    return _MALFORMED


def validate_injection(request: InjectionRequest, response: InjectionResponse) -> str | None:
    if len(response.scores) != len(request.segments):
        return _MALFORMED
    for seg, score in zip(request.segments, response.scores, strict=True):
        if seg.source != score.source or not _finite(score.p_injection):
            return _MALFORMED
    return None


class LocalDecider:
    name = "local"

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._timeout = settings.decider_timeout_s
        self._raw_dir: Path = settings.decisions_dir
        self._clock = clock
        self._client = httpx.AsyncClient(base_url=settings.decider_url, transport=transport)
        self._model_version: str | None = None
        self._down_since: float | None = None

    # -- health -----------------------------------------------------------------------------

    def _mark_down(self) -> None:
        self._model_version = None
        self._down_since = self._clock()

    async def _health(self) -> str | None:
        """The decider's model version while it is up; None while it is down (re-probed after
        ``HEALTH_RETRY_S``)."""
        if self._model_version is not None:
            return self._model_version
        if self._down_since is not None and self._clock() - self._down_since < HEALTH_RETRY_S:
            return None
        try:
            async with asyncio.timeout(min(self._timeout, HEALTH_BUDGET_S)):
                resp = await self._client.get("/healthz")
            health = (
                Health.model_validate_json(resp.content)
                if resp.status_code == httpx.codes.OK
                else None
            )
        except (httpx.HTTPError, TimeoutError, ValidationError, ValueError):
            health = None
        if health is None:
            self._mark_down()
            return None
        self._model_version = health.model_version
        self._down_since = None
        return self._model_version

    # -- transport --------------------------------------------------------------------------

    async def _post(
        self, path: str, body: BaseModel, budget_s: float
    ) -> tuple[bytes | None, str | None]:
        """(raw bytes, None) on 200, else (None, FallbackReason value). The body is streamed and
        abandoned as soon as it exceeds ``MAX_RESPONSE_BYTES``."""
        payload = body.model_dump_json()
        try:
            async with asyncio.timeout(budget_s):
                status, raw = await self._post_with_retry(path, payload)
        except TimeoutError:
            self._mark_down()
            return None, FallbackReason.TIMEOUT.value
        except httpx.HTTPError:
            self._mark_down()
            return None, FallbackReason.UNAVAILABLE.value
        if status != httpx.codes.OK:
            return None, FallbackReason.HTTP_ERROR.value
        if raw is None:
            return None, _MALFORMED
        return raw, None

    async def _post_with_retry(self, path: str, payload: str) -> tuple[int, bytes | None]:
        """(status, body); the body is None if it was larger than the cap."""
        attempts = 2
        for attempt in range(attempts):
            try:
                return await self._post_once(path, payload)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if attempt == attempts - 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises

    async def _post_once(self, path: str, payload: str) -> tuple[int, bytes | None]:
        headers = {"content-type": "application/json"}
        async with self._client.stream("POST", path, content=payload, headers=headers) as resp:
            if resp.status_code != httpx.codes.OK:
                return resp.status_code, b""
            chunks: list[bytes] = []
            size = 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    return resp.status_code, None
                chunks.append(chunk)
            return resp.status_code, b"".join(chunks)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _save_raw(self, raw: bytes) -> str | None:
        """Content-addressed raw response; returns ``sha256:<hex>`` (None if the disk refuses)."""
        digest = hashlib.sha256(raw).hexdigest()
        try:
            await asyncio.to_thread(self._write_raw, digest, raw)
        except OSError as exc:
            log.warning("decisions.raw_not_saved", error=type(exc).__name__)
            return None
        return f"sha256:{digest}"

    def _write_raw(self, digest: str, raw: bytes) -> None:
        self._raw_dir.mkdir(parents=True, exist_ok=True)
        final = self._raw_dir / f"{digest}.json"
        tmp = self._raw_dir / f".{digest}.{os.getpid()}.tmp"
        tmp.write_bytes(raw)
        tmp.replace(final)

    # -- the provider interface -------------------------------------------------------------

    async def decide(self, request: DecideRequest) -> DecisionAnswer:
        started = self._clock()
        if await self._health() is None:
            return DecisionAnswer(provider="local", error=FallbackReason.UNAVAILABLE.value)
        raw, error = await self._post("/v1/decide", request, self._timeout)
        if raw is None:
            return DecisionAnswer(provider="local", error=error)
        try:
            response = DecideResponse.model_validate_json(raw)
        except (ValidationError, ValueError):
            return DecisionAnswer(provider="local", error=_MALFORMED)
        problem = validate_decide(request, response)
        if problem:
            return DecisionAnswer(provider="local", error=problem)
        return DecisionAnswer(
            provider="local",
            model_version=response.model_version,
            answers=dict(response.answers),
            raw_ref=await self._save_raw(raw),
            latency_ms=int((self._clock() - started) * 1000),
        )

    async def score_injection(self, request: InjectionRequest) -> InjectionAnswer:
        started = self._clock()
        if await self._health() is None:
            return InjectionAnswer(provider="local", error=FallbackReason.UNAVAILABLE.value)
        raw, error = await self._post(
            "/v1/injection", request, self._timeout * INJECTION_TIMEOUT_FACTOR
        )
        if raw is None:
            return InjectionAnswer(provider="local", error=error)
        try:
            response = InjectionResponse.model_validate_json(raw)
        except (ValidationError, ValueError):
            return InjectionAnswer(provider="local", error=_MALFORMED)
        problem = validate_injection(request, response)
        if problem:
            return InjectionAnswer(provider="local", error=problem)
        return InjectionAnswer(
            provider="local",
            model_version=response.model_version,
            scores=response.scores,
            raw_ref=await self._save_raw(raw),
            latency_ms=int((self._clock() - started) * 1000),
        )
