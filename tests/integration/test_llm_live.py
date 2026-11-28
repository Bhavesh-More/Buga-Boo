"""Live LLM round trip (``pnpm run test:live``): one tiny cheap-tier call, recorded, replayed.

Skipped unless ``BB_MODE=live`` and the provider's key is set in ``.env``. Costs well under a
cent (cheap tier, short prompt). Records into a temp dir, never into ``traces/``.
"""

from pathlib import Path

import pytest

from bugaboo.config import Mode, Settings, SettingsError, load_settings
from bugaboo.llm.client import LLMRequest, ReplayClient, Tier, build_client

pytestmark = pytest.mark.live


@pytest.fixture
def live_cfg(tmp_path: Path) -> Settings:
    try:
        cfg = load_settings()
    except SettingsError as exc:
        pytest.skip(f"settings invalid: {exc}")
    if cfg.bb_mode is not Mode.LIVE:
        pytest.skip("BB_MODE is not live; set BB_MODE=live and the provider key to run")
    return cfg.model_copy(update={"llm_fixtures_dir": tmp_path})


async def test_record_and_replay_a_real_call(live_cfg: Settings, tmp_path: Path) -> None:
    request = LLMRequest(
        tier=Tier.CHEAP,
        system="Reply with exactly one word.",
        prompt="What is the capital of France?",
        max_tokens=2000,
        purpose="live smoke",
    )
    live = await build_client(live_cfg).complete(request)
    assert "paris" in live.text.lower()
    assert live.input_tokens > 0
    assert live.output_tokens > 0
    assert not live.replayed
    replayed = await ReplayClient(tmp_path).complete(request)
    assert replayed.text == live.text
    assert replayed.replayed
    assert replayed.usd == 0.0
