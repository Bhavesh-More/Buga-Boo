"""A fresh clone must work: bootstrap issues the forge token, and the gateway reads it only at
start, so the script has to restart the api after the token exists (found in the fresh-clone
audit: without it the first run ended 'no forge token')."""

from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "bootstrap.sh"


def test_bootstrap_restarts_the_api_after_the_token_is_issued() -> None:
    lines = [ln.strip() for ln in SCRIPT.read_text().splitlines()]
    run = next(
        i for i, ln in enumerate(lines) if ln.startswith("docker compose --profile setup run")
    )
    restart = next(i for i, ln in enumerate(lines) if ln.startswith("docker compose restart api"))
    wait = next(i for i, ln in enumerate(lines) if ln.startswith("docker compose up -d --wait api"))
    assert run < restart < wait
