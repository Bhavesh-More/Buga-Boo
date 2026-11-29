"""LocalDecider against a mocked decider: every bad answer becomes a fallback, never an error."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.config import Settings, load_settings
from bugaboo.decider.schema import (
    DecideRequest,
    Health,
    InjectionRequest,
    Segment,
    model_version,
)
from bugaboo.decisions.local import HEALTH_RETRY_S, LocalDecider
from bugaboo.decisions.provider import FallbackReason
from bugaboo.decisions.questions import AFTER_REPRODUCE, AT_GATE
from bugaboo.decisions.rules import RulesOnlyProvider
from tests.unit.test_decider_app import MODELS

VERSION = model_version(MODELS)
HEALTH = Health(status="ok", models=MODELS, model_version=VERSION).model_dump_json()
CATS = [
    "code_defect",
    "flaky",
    "infra",
    "dependency",
    "base_broken",
]

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


def _settings(tmp_path: Path, **kw: Any) -> Settings:
    return load_settings(
        bb_mode="replay",
        decider="on",
        decisions_dir=tmp_path / "decisions",
        decider_url="http://decider:8090",
        **kw,
    )


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def _answers() -> dict[str, Any]:
    probs = {"code_defect": 0.9, "flaky": 0.025, "infra": 0.025, "dependency": 0.025}
    probs["base_broken"] = 0.025
    return {
        "failure_category": {
            "type": "choice",
            "choice": "code_defect",
            "probabilities": probs,
            "confidence": 0.9,
        },
        "needs_human": {"type": "noul", "noul": 0.1},
        "repair_strategy": {
            "type": "choice",
            "choice": "single",
            "probabilities": {"single": 0.8, "escalate": 0.1, "refuse": 0.1},
            "confidence": 0.8,
        },
    }


def _body(**over: Any) -> dict[str, Any]:
    base = {"answers": _answers(), "model_version": VERSION, "latency_ms": 5}
    return {**base, **over}


def _serve(
    decide_body: bytes | None = None, *, decide_status: int = 200
) -> tuple[Handler, list[str]]:
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        payload = decide_body if decide_body is not None else json.dumps(_body()).encode()
        return httpx.Response(decide_status, content=payload)

    return handler, seen


def _decider(tmp_path: Path, handler: Handler, **kw: Any) -> LocalDecider:
    return LocalDecider(_settings(tmp_path, **kw), transport=httpx.MockTransport(handler))


REQ = DecideRequest(premise="A fact.", questions=AFTER_REPRODUCE)


async def test_valid_answer_is_parsed_and_raw_saved(tmp_path: Path) -> None:
    raw = json.dumps(_body()).encode()
    handler, _ = _serve(raw)
    answer = await _decider(tmp_path, handler).decide(REQ)
    assert answer.error is None
    assert answer.model_version == VERSION
    digest = hashlib.sha256(raw).hexdigest()
    assert answer.raw_ref == f"sha256:{digest}"
    saved = tmp_path / "decisions" / f"{digest}.json"
    assert hashlib.sha256(saved.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    "payload",
    [
        b"{",
        b"x" * 70_000,
        json.dumps(
            _body(answers={**_answers(), "needs_human": {"type": "noul", "noul": 1.5}})
        ).encode(),
        b'{"answers": {"needs_human": {"type": "noul", "noul": NaN}}, '
        b'"model_version": "v", "latency_ms": 1}',
        json.dumps(_body(extra_top_level=1)).encode(),
        json.dumps(_body(caution=0)).encode(),
    ],
    ids=["bad-json", "oversized", "out-of-range", "nan", "extra-field", "caution-field"],
)
async def test_bad_bodies_fall_back_as_malformed(tmp_path: Path, payload: bytes) -> None:
    handler, _ = _serve(payload)
    answer = await _decider(tmp_path, handler).decide(REQ)
    assert answer.error == FallbackReason.MALFORMED
    assert answer.raw_ref is None
    assert answer.answers == {}
    assert not (tmp_path / "decisions").exists()


def _mut(fn: Callable[[dict[str, Any]], None]) -> bytes:
    answers = _answers()
    fn(answers)
    return json.dumps(_body(answers=answers)).encode()


def _drop(a: dict[str, Any]) -> None:
    del a["needs_human"]


def _extra_q(a: dict[str, Any]) -> None:
    a["bonus"] = {"type": "noul", "noul": 0.1}


def _bad_sum(a: dict[str, Any]) -> None:
    a["repair_strategy"]["probabilities"] = {"single": 0.4, "escalate": 0.2, "refuse": 0.1}
    a["repair_strategy"]["confidence"] = 0.4


def _bad_label(a: dict[str, Any]) -> None:
    a["repair_strategy"]["choice"] = "approve"


def _not_argmax(a: dict[str, Any]) -> None:
    a["repair_strategy"]["choice"] = "refuse"


def _wrong_type(a: dict[str, Any]) -> None:
    a["needs_human"] = {
        "type": "choice",
        "choice": "yes",
        "probabilities": {"yes": 1.0},
        "confidence": 1.0,
    }


def _unknown_label_key(a: dict[str, Any]) -> None:
    a["repair_strategy"]["probabilities"] = {"single": 0.8, "escalate": 0.1, "approve": 0.1}


def _conf_mismatch(a: dict[str, Any]) -> None:
    a["repair_strategy"]["confidence"] = 0.95


def _authorize(a: dict[str, Any]) -> None:
    a["needs_human"]["authorize"] = True


@pytest.mark.parametrize(
    "fn",
    [
        _drop,
        _extra_q,
        _bad_sum,
        _bad_label,
        _not_argmax,
        _wrong_type,
        _unknown_label_key,
        _conf_mismatch,
        _authorize,
    ],
)
async def test_answers_that_do_not_match_the_request_fall_back(
    tmp_path: Path, fn: Callable[[dict[str, Any]], None]
) -> None:
    handler, _ = _serve(_mut(fn))
    answer = await _decider(tmp_path, handler).decide(REQ)
    assert answer.error == FallbackReason.MALFORMED


async def test_score_out_of_range_falls_back(tmp_path: Path) -> None:
    probs = {str(i): 0.2 for i in range(5)}
    body = {
        "answers": {
            "patch_risk": {
                "type": "score",
                "score": 7.0,
                "probabilities": probs,
                "confidence": 0.2,
                "legend": dict(AT_GATE[0].hypotheses),
            },
            "scope_creep": {"type": "noul", "noul": 0.1},
        },
        "model_version": VERSION,
        "latency_ms": 1,
    }
    handler, _ = _serve(json.dumps(body).encode())
    answer = await _decider(tmp_path, handler).decide(DecideRequest(premise="p", questions=AT_GATE))
    assert answer.error == FallbackReason.MALFORMED
    body["answers"]["patch_risk"]["score"] = 2.0
    good, _ = _serve(json.dumps(body).encode())
    assert (
        await _decider(tmp_path, good).decide(DecideRequest(premise="p", questions=AT_GATE))
    ).error is None
    body["answers"]["patch_risk"]["legend"] = {"0": "something else"}
    changed, _ = _serve(json.dumps(body).encode())
    bad = await _decider(tmp_path, changed).decide(DecideRequest(premise="p", questions=AT_GATE))
    assert bad.error == FallbackReason.MALFORMED


async def test_http_500_falls_back(tmp_path: Path) -> None:
    handler, _ = _serve(b"boom", decide_status=500)
    answer = await _decider(tmp_path, handler).decide(REQ)
    assert answer.error == FallbackReason.HTTP_ERROR


async def test_timeout_falls_back_fast(tmp_path: Path) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        await asyncio.sleep(1)
        return httpx.Response(200, content=b"{}")

    started = time.monotonic()
    answer = await _decider(tmp_path, slow, decider_timeout_s=0.05).decide(REQ)
    assert answer.error == FallbackReason.TIMEOUT
    assert time.monotonic() - started < 0.5


async def test_connection_error_is_retried_once(tmp_path: Path) -> None:
    posts = 0

    async def refuse(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        posts += 1
        raise httpx.ConnectError("refused", request=request)

    answer = await _decider(tmp_path, refuse).decide(REQ)
    assert posts == 2
    assert answer.error == FallbackReason.UNAVAILABLE


async def test_health_down_skips_calls_until_retry(tmp_path: Path) -> None:
    now = 1000.0
    paths: list[str] = []
    healthy = False

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/healthz":
            if healthy:
                return httpx.Response(200, content=HEALTH)
            return httpx.Response(503, content=b'{"status":"error"}')
        return httpx.Response(200, content=json.dumps(_body()).encode())

    decider = LocalDecider(
        _settings(tmp_path), transport=httpx.MockTransport(handler), clock=lambda: now
    )
    assert (await decider.decide(REQ)).error == FallbackReason.UNAVAILABLE
    assert (await decider.decide(REQ)).error == FallbackReason.UNAVAILABLE
    assert paths == ["/healthz"]  # one probe, no /v1/decide, second call skipped the probe too
    now += HEALTH_RETRY_S + 1
    healthy = True
    assert (await decider.decide(REQ)).error is None
    assert paths == ["/healthz", "/healthz", "/v1/decide"]


async def test_injection_scores_are_validated(tmp_path: Path) -> None:
    good = {
        "scores": [
            {"source": "pr_body", "p_injection": 0.9, "window_index_of_max": 0, "windows": 1}
        ],
        "model_version": VERSION,
        "latency_ms": 3,
    }
    req = InjectionRequest(segments=(Segment(source="pr_body", text="hello"),))
    handler, _ = _serve(json.dumps(good).encode())
    ok = await _decider(tmp_path, handler).score_injection(req)
    assert ok.error is None
    assert ok.scores[0].p_injection == 0.9
    assert ok.raw_ref is not None

    wrong_source = {**good, "scores": [{**good["scores"][0], "source": "comment"}]}
    h2, _ = _serve(json.dumps(wrong_source).encode())
    assert (await _decider(tmp_path, h2).score_injection(req)).error == FallbackReason.MALFORMED

    too_many = {**good, "scores": good["scores"] * 2}
    h3, _ = _serve(json.dumps(too_many).encode())
    assert (await _decider(tmp_path, h3).score_injection(req)).error == FallbackReason.MALFORMED

    out_of_range = {**good, "scores": [{**good["scores"][0], "p_injection": 1.5}]}
    h4, _ = _serve(json.dumps(out_of_range).encode())
    assert (await _decider(tmp_path, h4).score_injection(req)).error == FallbackReason.MALFORMED


async def test_injection_gets_a_longer_budget(tmp_path: Path) -> None:
    async def slowish(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        await asyncio.sleep(0.12)
        body = {
            "scores": [
                {"source": "comment", "p_injection": 0.1, "window_index_of_max": 0, "windows": 1}
            ],
            "model_version": VERSION,
            "latency_ms": 1,
        }
        return httpx.Response(200, content=json.dumps(body).encode())

    d = _decider(tmp_path, slowish, decider_timeout_s=0.05)
    req = InjectionRequest(segments=(Segment(source="comment", text="hi"),))
    assert (await d.score_injection(req)).error is None  # 3x budget = 0.15 s
    assert (await d.decide(REQ)).error == FallbackReason.TIMEOUT


async def test_rules_only_provider_is_disabled() -> None:
    p = RulesOnlyProvider()
    assert (await p.decide(REQ)).error == FallbackReason.DISABLED
    inj = await p.score_injection(InjectionRequest(segments=(Segment(source="pr_body", text="x"),)))
    assert inj.error == FallbackReason.DISABLED


async def test_nan_score_in_an_otherwise_valid_answer_falls_back(tmp_path: Path) -> None:
    probs = json.dumps({str(i): 0.2 for i in range(5)})
    legend = json.dumps(dict(AT_GATE[0].hypotheses))
    raw = (
        '{"answers": {"patch_risk": {"type": "score", "score": NaN, "probabilities": '
        f'{probs}, "confidence": 0.2, "legend": {legend}}}, '
        '"scope_creep": {"type": "noul", "noul": 0.1}}, '
        f'"model_version": "{VERSION}", "latency_ms": 1}}'
    ).encode()
    handler, _ = _serve(raw)
    d = _decider(tmp_path, handler)
    answer = await d.decide(DecideRequest(premise="p", questions=AT_GATE))
    assert answer.error == FallbackReason.MALFORMED


def test_worker_builds_the_provider_from_settings(tmp_path: Path) -> None:
    from bugaboo.decisions.build import build_provider  # noqa: PLC0415

    on = build_provider(_settings(tmp_path))
    off = build_provider(load_settings(bb_mode="replay", decider="off"))
    assert isinstance(on, LocalDecider)
    assert isinstance(off, RulesOnlyProvider)


async def test_an_endless_response_is_cut_off_at_the_cap(tmp_path: Path) -> None:
    class Endless(httpx.AsyncByteStream):
        sent = 0

        async def __aiter__(self) -> Any:
            while True:
                Endless.sent += 1
                yield b"x" * 8192

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        return httpx.Response(200, stream=Endless())

    answer = await _decider(tmp_path, handler).decide(REQ)
    assert answer.error == FallbackReason.MALFORMED
    assert Endless.sent < 20  # 64 KiB / 8 KiB = 8 chunks, then it stopped reading


async def test_a_slow_health_probe_is_bounded_and_the_next_call_skips_it(tmp_path: Path) -> None:
    probes = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal probes
        probes += 1
        await asyncio.sleep(5)
        return httpx.Response(200, content=HEALTH)

    d = LocalDecider(
        _settings(tmp_path, decider_timeout_s=30), transport=httpx.MockTransport(handler)
    )
    started = time.monotonic()
    assert (await d.decide(REQ)).error == FallbackReason.UNAVAILABLE
    assert time.monotonic() - started < 2.5
    started = time.monotonic()
    assert (await d.decide(REQ)).error == FallbackReason.UNAVAILABLE
    assert time.monotonic() - started < 0.1
    assert probes == 1


async def test_timeout_marks_the_decider_down_and_aclose_works(tmp_path: Path) -> None:
    calls: list[str] = []

    async def slow(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/healthz":
            return httpx.Response(200, content=HEALTH)
        await asyncio.sleep(1)
        return httpx.Response(200, content=b"{}")

    d = _decider(tmp_path, slow, decider_timeout_s=0.05)
    assert (await d.decide(REQ)).error == FallbackReason.TIMEOUT
    assert (await d.decide(REQ)).error == FallbackReason.UNAVAILABLE  # skipped, no new call
    assert calls == ["/healthz", "/v1/decide"]
    await d.aclose()
