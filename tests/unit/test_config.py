from pathlib import Path

import pytest

from bugaboo.config import DeciderSwitch, Mode, Settings, SettingsError, load_settings


def test_replay_mode_needs_no_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    s = load_settings(bb_mode="replay", anthropic_api_key=None)
    assert s.bb_mode is Mode.REPLAY


def test_live_mode_names_missing_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(SettingsError, match="ANTHROPIC_API_KEY"):
        load_settings(bb_mode="live", llm_provider="anthropic")


def test_sandbox_network_must_be_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match="SANDBOX_NETWORK"):
        load_settings(sandbox_network="bridge")


def test_bad_value_names_the_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match="MAX_CANDIDATES"):
        load_settings(max_candidates=9)


def test_empty_key_counts_as_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match="ANTHROPIC_API_KEY"):
        load_settings(bb_mode="live", anthropic_api_key="  ")


def test_every_setting_is_documented_in_env_example() -> None:
    example = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    lines = [ln for ln in example.splitlines() if "=" in ln and not ln.startswith("#")]
    keys = {ln.split("=", 1)[0] for ln in lines}
    missing = {name.upper() for name in Settings.model_fields} - keys
    assert not missing, f"add to .env.example with a comment: {sorted(missing)}"


def test_decider_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ("DECIDER", "DECIDER_URL", "DECIDER_TIMEOUT_S", "DECISIONS_DIR"):
        monkeypatch.delenv(key, raising=False)
    s = load_settings()
    assert s.decider is DeciderSwitch.OFF
    assert s.decider_url == "http://decider:8090"
    assert s.decider_timeout_s == 4.0


def test_decider_timeout_bounds_name_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match="DECIDER_TIMEOUT_S"):
        load_settings(decider_timeout_s=0)
