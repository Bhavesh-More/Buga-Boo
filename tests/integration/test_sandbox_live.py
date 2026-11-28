"""Live sandbox checks against the host Docker daemon (``pnpm run test:live``).

Runs the real ``bugaboo-sandbox`` image (built by ``pnpm run up``) in host mode: workspace
bind-mounted, Docker reached through the host socket. The in-stack path (worker -> socket
proxy -> named-volume sub-path) is exercised by ``pnpm run sandbox:smoke`` in the worker.
"""

import json
import shutil
import subprocess
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from bugaboo.sandbox.pytest_report import parse_report, pytest_argv
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxLimits

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "seed"
IMAGE = "bugaboo-sandbox:0.1.0"
SOCKETS = (Path("/var/run/docker.sock"), Path.home() / ".docker/run/docker.sock")


def _socket() -> Path:
    for sock in SOCKETS:
        if sock.exists():
            return sock
    pytest.skip("no Docker socket on this host")


def _limits(**kw: object) -> SandboxLimits:
    base = {"image": IMAGE, "cpus": 1.0, "memory": "512m", "timeout_s": 60}
    return SandboxLimits(**{**base, **kw})  # type: ignore[arg-type]


@pytest.fixture
async def runner() -> AsyncIterator[DockerSandboxRunner]:
    sock = _socket()
    async with DockerSandboxRunner(_limits(), f"unix://{sock}") as r:
        try:
            await r.image_digest()
        except Exception:  # noqa: BLE001 - any failure here means: environment not ready
            pytest.skip(f"{IMAGE} not built; run `pnpm run up`")
        yield r


def _repo(tmp_path: Path, scenario: str | None = None) -> Path:
    repo = tmp_path / "ws"
    shutil.copytree(SEED / "invoicekit", repo, ignore=shutil.ignore_patterns("__pycache__"))
    if scenario:
        git = shutil.which("git") or "git"
        subprocess.run([git, "init", "-q"], cwd=repo, check=True)  # noqa: S603
        patch = SEED / "scenarios" / f"{scenario}.patch"
        subprocess.run([git, "apply", str(patch)], cwd=repo, check=True)  # noqa: S603
    return repo


async def test_main_is_green_in_the_sandbox(runner: DockerSandboxRunner, tmp_path: Path) -> None:
    result = await runner.run(_repo(tmp_path), pytest_argv(), run_id="live-main")
    assert result.report_json is not None, result.stdout_tail
    outcomes = parse_report(result.report_json)
    assert outcomes.green
    assert len(outcomes.passed) == 30
    assert result.image_digest.startswith("sha256:")


async def test_s1_fails_exactly_its_two_tests(runner: DockerSandboxRunner, tmp_path: Path) -> None:
    manifest = tomllib.loads((SEED / "scenarios" / "S1-off-by-one-tax.toml").read_text())
    result = await runner.run(_repo(tmp_path, "S1-off-by-one-tax"), pytest_argv(), run_id="live-s1")
    assert result.exit_code == 1
    assert result.report_json is not None
    outcomes = parse_report(result.report_json)
    assert outcomes.failed == set(manifest["failing_tests"])
    assert len(outcomes.passed) == 28


async def _py(runner: DockerSandboxRunner, tmp_path: Path, code: str) -> tuple[int, str]:
    result = await runner.run(tmp_path, ("python", "-c", code))
    return result.exit_code, result.stdout_tail


async def test_no_network(runner: DockerSandboxRunner, tmp_path: Path) -> None:
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 80), timeout=3)\n"
        "    print('NETWORK-OPEN')\n"
        "except OSError as e:\n"
        "    print('blocked', type(e).__name__)\n"
        "try:\n"
        "    socket.getaddrinfo('gitea', 3000); print('DNS-OPEN')\n"
        "except OSError:\n"
        "    print('no dns')\n"
        "routes = open('/proc/net/route').read().splitlines()[1:]\n"
        "print('routes', len(routes))\n"
        "up = [n for n in open('/proc/net/dev').read().split() if n.endswith(':')]\n"
        "state = {n[:-1]: open(f'/sys/class/net/{n[:-1]}/operstate').read().strip() for n in up}\n"
        "print('up', sorted(k for k, v in state.items() if v == 'up'))\n"
    )
    rc, out = await _py(runner, tmp_path, code)
    assert rc == 0
    assert "NETWORK-OPEN" not in out
    assert "blocked" in out
    assert "DNS-OPEN" not in out
    assert "no dns" in out
    assert "routes 0" in out  # no route anywhere, not even a default gateway
    assert "up []" in out  # no interface is up except loopback (whose state is 'unknown')


async def test_root_is_read_only_and_tmp_is_writable(
    runner: DockerSandboxRunner, tmp_path: Path
) -> None:
    code = (
        "import os\n"
        "for p in ('/etc/pwned', '/usr/pwned', '/pwned'):\n"
        "    try:\n"
        "        open(p, 'w').write('x'); print('WROTE', p)\n"
        "    except OSError as e:\n"
        "        print('ro', p, e.errno)\n"
        "open('/tmp/ok', 'w').write('x'); print('tmp ok')\n"
        "print('uid', os.getuid())\n"
    )
    rc, out = await _py(runner, tmp_path, code)
    assert rc == 0, out
    assert "WROTE" not in out
    assert out.count("ro /") == 3
    assert "tmp ok" in out
    assert "uid 10001" in out


async def test_no_secrets_in_environment(
    runner: DockerSandboxRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORGE_TOKEN", "must-not-leak")
    rc, out = await _py(runner, tmp_path, "import os, json; print(json.dumps(sorted(os.environ)))")
    assert rc == 0
    names = set(json.loads(out.strip().splitlines()[-1]))
    assert "FORGE_TOKEN" not in names
    assert "must-not-leak" not in out
    assert names <= {
        "HOME",
        "PATH",
        "HOSTNAME",
        "LANG",
        "GPG_KEY",
        "PYTHON_VERSION",
        "PYTHON_SHA256",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONUNBUFFERED",
        "PYTHONPATH",
    }


async def test_memory_cap_kills_the_process(tmp_path: Path) -> None:
    sock = _socket()
    async with DockerSandboxRunner(_limits(memory="128m"), f"unix://{sock}") as r:
        rc, _ = await _py(r, tmp_path, "x = bytearray(512 * 1024 * 1024); print('allocated')")
    assert rc == 137  # SIGKILL from the OOM killer


async def test_wall_clock_timeout_kills_and_removes(tmp_path: Path) -> None:
    sock = _socket()
    async with DockerSandboxRunner(_limits(timeout_s=2), f"unix://{sock}") as r:
        result = await r.run(tmp_path, ("sleep", "60"), run_id="live-timeout")
    assert result.timed_out
    assert result.duration_s < 15
    transport = httpx.AsyncHTTPTransport(uds=str(sock))
    async with httpx.AsyncClient(transport=transport, base_url="http://docker") as docker:
        flt = json.dumps({"label": ["bugaboo.run_id=live-timeout"]})
        resp = await docker.get("/containers/json", params={"all": "true", "filters": flt})
        left = resp.json()
    assert left == []
