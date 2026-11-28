from pathlib import Path

from bugaboo.worker.main import HEARTBEAT_STALE_S, is_healthy


def test_heartbeat_health(tmp_path: Path) -> None:
    beat = tmp_path / "hb"
    assert not is_healthy(beat)
    beat.write_text("1000.0")
    assert is_healthy(beat, now=1000.0 + 1)
    assert not is_healthy(beat, now=1000.0 + HEARTBEAT_STALE_S + 1)
