"""ProviderClient request shape and response handling, against fake provider endpoints."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import openai
import pytest
from structlog.testing import capture_logs

from bugaboo.config import load_settings
from bugaboo.llm.client import (
    FALLBACK_BETA,
    LLMAuthError,
    LLMError,
    LLMRefusalError,
    LLMRequest,
    ProviderClient,
    Tier,
    cost_usd,
)

KEY = "sk-test-not-a-real-key-123456"
Handler = Callable[[httpx2.Request], httpx2.Response]


def _message(model: str, **over: Any) -> dict[str, Any]:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "def fix(): "},
            {"type": "text", "text": "return 1"},
        ],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 500},
    }
    body.update(over)
    return body


class Recorder:
    def __init__(self, reply: Callable[[dict[str, Any]], httpx2.Response]) -> None:
        self.reply = reply
        self.requests: list[tuple[httpx2.Request, dict[str, Any]]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.requests.append((request, body))
        return self.reply(body)


def _anthropic(handler: Handler, tmp_path: Path, **settings: Any) -> ProviderClient:
    cfg = load_settings(bb_mode="live", anthropic_api_key=KEY, **settings)
    sdk = anthropic.AsyncAnthropic(
        api_key=KEY,
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ProviderClient(cfg, anthropic_client=sdk)


def _openai(handler: Handler, provider: str) -> ProviderClient:
    key_field = f"{provider}_api_key"
    cfg = load_settings(
        bb_mode="live", llm_provider=provider, **{key_field: KEY}, model_strong="gpt-x"
    )
    base = "https://openrouter.ai/api/v1" if provider == "openrouter" else None
    sdk = openai.AsyncOpenAI(
        api_key=KEY,
        base_url=base,
        max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return ProviderClient(cfg, openai_client=sdk)


REQ = LLMRequest(
    tier=Tier.STRONG, system="You fix bugs.", prompt="tests fail", max_tokens=4000, purpose="patch"
)


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)


# -- Anthropic ------------------------------------------------------------------------------


async def test_anthropic_strong_request_shape_with_fallback(tmp_path: Path) -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_message("claude-opus-5-5")))
    resp = await _anthropic(rec, tmp_path).complete(REQ)
    request, body = rec.requests[0]
    assert request.url.path == "/v1/messages"
    assert FALLBACK_BETA in request.headers.get("anthropic-beta", "")
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 4000
    assert body["system"] == "You fix bugs."
    assert body["messages"] == [{"role": "user", "content": "tests fail"}]
    assert body["output_config"] == {"effort": "high"}
    assert body["fallbacks"] == "default"
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in body
    assert resp.text == "def fix(): return 1"  # text blocks joined, thinking ignored
    assert (resp.input_tokens, resp.output_tokens) == (1000, 500)
    assert resp.usd == pytest.approx(1000 * 4 / 1e6 + 500 * 20 / 1e6)
    assert resp.priced
    assert not resp.replayed


async def test_anthropic_cheap_tier_has_low_effort_and_no_fallback(tmp_path: Path) -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_message("claude-haiku-5-5")))
    cheap = REQ.model_copy(update={"tier": Tier.CHEAP})
    await _anthropic(rec, tmp_path).complete(cheap)
    request, body = rec.requests[0]
    assert body["model"] == "claude-haiku-5-5"
    assert body["output_config"] == {"effort": "low"}
    assert "fallbacks" not in body
    assert FALLBACK_BETA not in request.headers.get("anthropic-beta", "")


async def test_anthropic_refusal_raises(tmp_path: Path) -> None:
    reply = _message(
        "claude-opus-5-5",
        stop_reason="refusal",
        content=[],
        stop_details={"type": "refusal", "category": "cyber", "explanation": "no"},
    )
    rec = Recorder(lambda b: httpx2.Response(200, json=reply))
    with pytest.raises(LLMRefusalError, match="cyber"):
        await _anthropic(rec, tmp_path).complete(REQ)


async def test_anthropic_max_tokens_is_flagged_truncated(tmp_path: Path) -> None:
    rec = Recorder(
        lambda b: httpx2.Response(200, json=_message("claude-opus-5-5", stop_reason="max_tokens"))
    )
    resp = await _anthropic(rec, tmp_path).complete(REQ)
    assert resp.truncated


@pytest.mark.parametrize(
    ("code", "exc"), [(401, LLMAuthError), (403, LLMAuthError), (400, LLMError), (529, LLMError)]
)
async def test_anthropic_errors_are_wrapped_without_the_key(
    tmp_path: Path, code: int, exc: type[LLMError]
) -> None:
    err = {"type": "error", "error": {"type": "x", "message": "nope"}}
    rec = Recorder(lambda b: httpx2.Response(code, json=err))
    with capture_logs() as logs, pytest.raises(exc) as info:
        await _anthropic(rec, tmp_path).complete(REQ)
    assert KEY not in str(info.value)
    assert KEY not in repr(logs)


async def test_unknown_model_is_unpriced(tmp_path: Path) -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_message("claude-custom-x")))
    resp = await _anthropic(rec, tmp_path, model_strong="claude-custom-x").complete(REQ)
    assert (resp.usd, resp.priced) == (0.0, False)


# -- OpenAI / OpenRouter ---------------------------------------------------------------------


def _chat(content: str | None = "patched", finish: str = "stop", **msg: Any) -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "gpt-x",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, **msg},
                "finish_reason": finish,
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


async def test_openai_request_shape() -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_chat()))
    resp = await _openai(rec, "openai").complete(REQ)
    request, body = rec.requests[0]
    assert request.url.host == "api.openai.com"
    assert body["model"] == "gpt-x"
    assert body["max_completion_tokens"] == 4000
    assert "max_tokens" not in body
    assert body["messages"] == [
        {"role": "system", "content": "You fix bugs."},
        {"role": "user", "content": "tests fail"},
    ]
    assert resp.text == "patched"
    assert (resp.input_tokens, resp.output_tokens, resp.priced) == (10, 5, False)


async def test_openrouter_uses_its_base_url_and_max_tokens() -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_chat()))
    await _openai(rec, "openrouter").complete(REQ)
    request, body = rec.requests[0]
    assert request.url.host == "openrouter.ai"
    assert body["max_tokens"] == 4000


async def test_openai_content_filter_and_refusal_raise() -> None:
    for reply in (_chat(None, "content_filter"), _chat(None, "stop", refusal="I can't")):
        rec = Recorder(lambda b, r=reply: httpx2.Response(200, json=r))
        with pytest.raises(LLMRefusalError):
            await _openai(rec, "openai").complete(REQ)


async def test_openai_length_is_truncated_and_401_is_auth() -> None:
    rec = Recorder(lambda b: httpx2.Response(200, json=_chat("part", "length")))
    assert (await _openai(rec, "openai").complete(REQ)).truncated
    bad = Recorder(lambda b: httpx2.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(LLMAuthError):
        await _openai(bad, "openai").complete(REQ)


def test_cost_table() -> None:
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000) == (0.6, True)
    assert cost_usd("unknown", 10, 10) == (0.0, False)


def test_openrouter_free_models_are_priced_at_zero() -> None:
    from bugaboo.llm.client import cost_usd  # noqa: PLC0415

    assert cost_usd("nvidia/nemotron-3.5-super-vl:free", 10_000, 5_000) == (0.0, True)
    assert cost_usd("some/unknown-model", 10, 5) == (0.0, False)  # unknown stays "unpriced"
