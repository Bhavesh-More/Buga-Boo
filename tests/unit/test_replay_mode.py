"""Feature 3: replay mode says so, everywhere a reader looks, and recordings stay clean."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.llm.client import LLMRequest, ReplayClient, Tier, fixture_path
from bugaboo.pipeline.evidence import render
from bugaboo.pipeline.state import Outcome
from tests.unit.test_evidence_layout import AUTHOR, CONTRACT, fixed_state

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "traces" / "llm-fixtures"


async def test_a_replayed_reply_carries_its_request_key(tmp_path: Path) -> None:
    req = LLMRequest(tier=Tier.CHEAP, system="s", prompt="p", purpose="t")
    from bugaboo.llm.client import Fixture, LLMResponse  # noqa: PLC0415

    resp = LLMResponse(text="{}", model="m", input_tokens=1, output_tokens=1, usd=0.0)
    from datetime import UTC, datetime  # noqa: PLC0415

    path = fixture_path(tmp_path, req)
    fixture = Fixture(key=req.key(), recorded_at=datetime.now(UTC), request=req, response=resp)
    path.write_text(fixture.model_dump_json())
    reply = await ReplayClient(tmp_path).complete(req)
    assert reply.replayed is True
    assert reply.request_key == req.key()
    assert '"request_key"' not in path.read_text()  # recordings do not store it


def test_the_comment_footer_says_when_the_replies_were_replayed() -> None:
    state = fixed_state()
    live = render(state, Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT)
    replay = render(state, Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT, replayed=True)
    assert "replayed from recorded model responses" not in live
    assert "replayed from recorded model responses" in replay
    assert check_outgoing_text(replay, pr_author=AUTHOR).verdict.value == "ALLOW"


@pytest.mark.skipif(not FIXTURES.exists(), reason="no committed recordings")
def test_committed_recordings_hold_no_credentials() -> None:
    """Recordings hold the request and the model's reply only: no header, no key."""
    bad = re.compile(
        r"authorization|x-api-key|bearer\s+[A-Za-z0-9._-]{12,}|sk-[A-Za-z0-9_-]{16,}|"
        r"ghp_[A-Za-z0-9]{16,}|api[_-]?key\"\s*:\s*\"[^\"]{8,}",
        re.IGNORECASE,
    )
    hits = [p.name for p in FIXTURES.glob("*.json") if bad.search(p.read_text())]
    assert hits == []
    for path in FIXTURES.glob("*.json"):
        assert set(json.loads(path.read_text())) <= {
            "version",
            "key",
            "recorded_at",
            "request",
            "response",
        }
