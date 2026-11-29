"""The running decider container (``pnpm run up:decider`` first; ``pnpm run test:live``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[2]
PROFILE = ["docker", "compose", "--profile", "decider"]


def _compose(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*PROFILE, *args], cwd=ROOT, capture_output=True, text=True, timeout=60, check=check
    )


@pytest.fixture(scope="module", autouse=True)
def _decider_is_healthy() -> None:
    ps = _compose("ps", "decider", "--format", "{{.Health}}")
    if "healthy" not in ps.stdout.split():
        pytest.skip("decider is not running; start it with `pnpm run up:decider`")


def test_healthz_reports_pinned_models() -> None:
    code = (
        "import urllib.request,json;"
        "print(urllib.request.urlopen('http://decider:8090/healthz',timeout=10).read().decode())"
    )
    out = _compose("exec", "-T", "worker", "python", "-c", code, check=True).stdout
    body = json.loads(out)
    assert body["status"] == "ok"
    revisions = {m["role"]: m["revision"] for m in body["models"]}
    assert revisions == {
        "nli": "8e7e5af5983a0ddb1a5b45a38b129ab69e2258e8",
        "inj": "90c9989b1a342275dd0d1a95aad283c04e075671",
    }
    assert body["model_version"].startswith("nli:deberta-v3-base-zeroshot-v2.0@8e7e5af")


def test_decider_has_no_internet() -> None:
    code = "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
    out = _compose("exec", "-T", "decider", "python", "-c", code)
    assert out.returncode != 0
