"""Trust boundaries in docker-compose.yml, read from the resolved config (what Docker will run).

Found in the pre-submission audit: ``.env`` is loaded into every service, so the worker held the
Gitea admin password and the webhook secret it has no use for.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def services() -> dict[str, dict[str, object]]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker is not installed")
    proc = subprocess.run(
        [
            docker,
            "compose",
            "--profile",
            "decider",
            "--profile",
            "setup",
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"docker compose config unavailable: {proc.stderr[:120]}")
    return dict(json.loads(proc.stdout)["services"])


def _env(svc: dict[str, object]) -> dict[str, str]:
    return dict(svc.get("environment") or {})  # type: ignore[call-overload]


def test_worker_holds_no_forge_token_admin_password_or_webhook_secret(
    services: dict[str, dict[str, object]],
) -> None:
    env = _env(services["worker"])
    assert env["FORGE_TOKEN"] == ""
    assert env["FORGE_TOKEN_FILE"] == "/nonexistent"
    assert env["GITEA_ADMIN_PASSWORD"] == ""
    assert env["WEBHOOK_SECRET"] == ""
    mounts = [str(v) for v in services["worker"].get("volumes", [])]  # type: ignore[attr-defined]
    assert not any("secrets" in m or "docker.sock" in m for m in mounts)


def test_api_has_no_admin_password_and_only_it_mounts_the_secrets(
    services: dict[str, dict[str, object]],
) -> None:
    assert _env(services["api"])["GITEA_ADMIN_PASSWORD"] == ""
    holders = {
        name
        for name, svc in services.items()
        if any("forge-secrets" in str(v) for v in svc.get("volumes", []))  # type: ignore[attr-defined]
    }
    assert holders == {"api", "bootstrap"}  # the gateway lives in the api; bootstrap writes them


def test_only_the_socket_proxy_mounts_the_docker_socket(
    services: dict[str, dict[str, object]],
) -> None:
    holders = {
        name
        for name, svc in services.items()
        if any("docker.sock" in str(v) for v in svc.get("volumes", []))  # type: ignore[attr-defined]
    }
    assert holders == {"docker-socket-proxy"}
