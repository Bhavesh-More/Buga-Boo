"""Unit and policy tests never read the developer's `.env`: they see defaults and explicit
overrides only, so a local LLM key, provider or budget can never change a result."""

import pytest

from bugaboo.config import Settings


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
