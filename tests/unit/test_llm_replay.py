"""Record and replay: same request -> same response, no key, $0, clear miss errors."""

from pathlib import Path

import pytest

from bugaboo.config import load_settings
from bugaboo.llm import client as llm
from bugaboo.llm.client import (
    LLMReplayMissError,
    LLMRequest,
    LLMResponse,
    RecordingClient,
    ReplayClient,
    Tier,
    build_client,
    fixture_path,
)

REQ = LLMRequest(tier=Tier.STRONG, system="sys", prompt="fix tax.py", purpose="Patch: S1")


class FakeLive:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(
            text=f"answer to {request.prompt}",
            model="claude-opus-5-5",
            input_tokens=100,
            output_tokens=50,
            usd=0.0014,
        )


async def test_record_then_replay_returns_the_same_answer_for_free(tmp_path: Path) -> None:
    live = FakeLive()
    recorded = await RecordingClient(live, tmp_path).complete(REQ)
    replayed = await ReplayClient(tmp_path).complete(REQ)
    assert live.calls == 1
    assert replayed.text == recorded.text
    assert replayed.model == recorded.model
    assert (replayed.input_tokens, replayed.output_tokens) == (100, 50)
    assert replayed.replayed is True
    assert replayed.usd == 0.0
    assert fixture_path(tmp_path, REQ).name.startswith("patch-s1-")


async def test_any_change_to_the_request_is_a_miss(tmp_path: Path) -> None:
    await RecordingClient(FakeLive(), tmp_path).complete(REQ)
    replay = ReplayClient(tmp_path)
    for change in (
        {"prompt": "fix money.py"},
        {"system": "other"},
        {"tier": Tier.CHEAP},
        {"max_tokens": 10},
    ):
        with pytest.raises(LLMReplayMissError, match="BB_MODE=live"):
            await replay.complete(REQ.model_copy(update=change))


def test_key_is_stable_and_provider_independent() -> None:
    same = LLMRequest(tier=Tier.STRONG, system="sys", prompt="fix tax.py", purpose="Patch: S1")
    assert REQ.key() == same.key()
    assert len(REQ.key()) == 64


async def test_corrupt_or_mismatched_fixture_is_a_miss(tmp_path: Path) -> None:
    path = fixture_path(tmp_path, REQ)
    path.write_text("{not json")
    with pytest.raises(LLMReplayMissError, match="unreadable"):
        await ReplayClient(tmp_path).complete(REQ)
    other = REQ.model_copy(update={"prompt": "x"})
    await RecordingClient(FakeLive(), tmp_path).complete(other)
    fixture_path(tmp_path, other).replace(path)  # right name, wrong content
    with pytest.raises(LLMReplayMissError, match="does not match"):
        await ReplayClient(tmp_path).complete(REQ)


async def test_fixture_contains_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-never-be-written")
    await RecordingClient(FakeLive(), tmp_path).complete(REQ)
    assert "sk-should-never" not in fixture_path(tmp_path, REQ).read_text()


def test_replay_mode_never_builds_a_provider_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def boom(*a: object, **k: object) -> None:
        raise AssertionError("provider client constructed in replay mode")

    monkeypatch.setattr(llm, "ProviderClient", boom)
    client = build_client(load_settings(bb_mode="replay", llm_fixtures_dir=tmp_path))
    assert isinstance(client, ReplayClient)


def test_live_mode_records(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    client = build_client(
        load_settings(bb_mode="live", anthropic_api_key="sk-x", llm_fixtures_dir=tmp_path)
    )
    assert isinstance(client, RecordingClient)
