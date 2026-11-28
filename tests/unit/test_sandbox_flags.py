"""Sandbox isolation (SANDBOX_ISOLATION): the exact container spec, lifecycle and cleanup."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.config import load_settings
from bugaboo.sandbox.pytest_report import parse_report, pytest_argv
from bugaboo.sandbox.runner import (
    SANDBOX_ENV,
    DockerSandboxRunner,
    SandboxError,
    SandboxLimits,
    container_spec,
    demux_logs,
    parse_memory,
    workspace_mount,
)

LIMITS = SandboxLimits(image="bugaboo-sandbox:0.1.0", cpus=1.0, memory="1g", timeout_s=5)
IMAGE_ID = "sha256:" + "f" * 64


def frame(data: bytes, stream: int = 1) -> bytes:
    return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


class FakeDocker:
    """Records every Engine API call. ``hang`` makes /wait never return (timeout path)."""

    def __init__(self, *, exit_code: int = 0, hang: bool = False, fail_start: bool = False) -> None:
        self.calls: list[str] = []
        self.created: dict[str, Any] | None = None
        self.exit_code = exit_code
        self.hang = hang
        self.fail_start = fail_start
        self.report: str | None = None
        self.workspace: Path | None = None

    async def handle(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911
        path = request.url.path.removeprefix("/v1.47")
        self.calls.append(f"{request.method} {path}")
        if path.startswith("/images/"):
            return httpx.Response(200, json={"Id": IMAGE_ID})
        if path == "/containers/create":
            self.created = json.loads(request.content)
            return httpx.Response(201, json={"Id": "c" * 64})
        if path.endswith("/start"):
            return httpx.Response(500, text="boom") if self.fail_start else httpx.Response(204)
        if path.endswith("/wait"):
            if self.hang:
                await asyncio.sleep(3600)
            if self.report is not None and self.workspace is not None:
                (self.workspace / ".bugaboo" / "pytest-report.json").write_text(self.report)
            return httpx.Response(200, json={"StatusCode": self.exit_code})
        if path.endswith("/logs"):
            return httpx.Response(
                200, content=frame(b"2 failed, 28 passed\n") + frame(b"warn\n", 2)
            )
        if path.endswith("/kill"):
            return httpx.Response(204)
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)


def _runner(fake: FakeDocker, limits: SandboxLimits = LIMITS, **kw: Any) -> DockerSandboxRunner:
    return DockerSandboxRunner(
        limits, "tcp://docker-socket-proxy:2375", transport=httpx.MockTransport(fake.handle), **kw
    )


# -- the spec -------------------------------------------------------------------------------


def test_container_spec_is_locked_down(tmp_path: Path) -> None:
    mount = workspace_mount(tmp_path, "", Path("/data"))
    spec = container_spec(LIMITS, ("python", "-m", "pytest"), mount, "run-1")
    host = spec["HostConfig"]
    assert spec["NetworkDisabled"] is True
    assert host["NetworkMode"] == "none"
    assert host["ReadonlyRootfs"] is True
    assert host["Privileged"] is False
    assert host["CapDrop"] == ["ALL"]
    assert "CapAdd" not in host
    assert host["SecurityOpt"] == ["no-new-privileges:true"]
    assert host["NanoCpus"] == 1_000_000_000
    assert host["Memory"] == host["MemorySwap"] == 1024**3
    assert host["PidsLimit"] == 256
    assert host["Tmpfs"] == {"/tmp": "rw,noexec,nosuid,nodev,size=64m"}
    assert host["Mounts"] == [mount]
    assert "Binds" not in host
    assert spec["User"] == "10001:10001"
    assert spec["Labels"] == {"bugaboo.sandbox": "1", "bugaboo.run_id": "run-1"}


def test_sandbox_env_is_fixed_and_secret_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FORGE_TOKEN", "leak-me")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak-me-too")
    spec = container_spec(LIMITS, ("true",), workspace_mount(tmp_path, "", Path("/data")), "r")
    assert spec["Env"] == list(SANDBOX_ENV)
    assert "leak-me" not in json.dumps(spec)
    assert all(not e.startswith(("FORGE", "ANTHROPIC", "OPENAI", "GITEA")) for e in spec["Env"])


def test_network_other_than_none_is_refused(tmp_path: Path) -> None:
    open_net = LIMITS.model_copy(update={"network": "bridge"})
    with pytest.raises(SandboxError, match="none"):
        container_spec(open_net, ("true",), workspace_mount(tmp_path, "", Path("/data")), "r")


def test_volume_mode_mounts_only_this_workspace() -> None:
    mount = workspace_mount(Path("/data/workspaces/run-1/c0"), "bugaboo_app-data", Path("/data"))
    assert mount == {
        "Type": "volume",
        "Source": "bugaboo_app-data",
        "Target": "/workspace",
        "ReadOnly": False,
        "VolumeOptions": {"Subpath": "workspaces/run-1/c0", "NoCopy": True},
    }


@pytest.mark.parametrize("ws", ["/etc", "/data", "/data/../etc"])
def test_volume_mode_refuses_paths_outside_or_equal_to_root(ws: str) -> None:
    with pytest.raises(SandboxError):
        workspace_mount(Path(ws), "bugaboo_app-data", Path("/data"))


def test_settings_feed_the_limits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    s = load_settings(sandbox_cpus=0.5, sandbox_memory="512m", sandbox_timeout_s=30)
    limits = SandboxLimits.from_settings(s)
    assert (limits.cpus, limits.memory, limits.timeout_s, limits.network) == (
        0.5,
        "512m",
        30,
        "none",
    )


@pytest.mark.parametrize(
    ("raw", "n"), [("1g", 1024**3), ("512m", 512 * 1024**2), ("64kb", 65536), ("100", 100)]
)
def test_parse_memory(raw: str, n: int) -> None:
    assert parse_memory(raw) == n


def test_parse_memory_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="memory"):
        parse_memory("lots")


# -- lifecycle ------------------------------------------------------------------------------


async def test_run_lifecycle_and_result(tmp_path: Path) -> None:
    fake = FakeDocker(exit_code=1)
    fake.workspace = tmp_path
    fake.report = '{"exitcode": 1, "tests": []}'
    async with _runner(fake) as runner:
        result = await runner.run(tmp_path, pytest_argv(), run_id="run-1")
    assert [c.split()[0] + " " + c.split()[1].split("/")[-1] for c in fake.calls] == [
        "GET json",
        "POST create",
        "POST start",
        "POST wait",
        "GET logs",
        f"DELETE {'c' * 64}",
    ]
    assert result.exit_code == 1
    assert not result.timed_out
    assert result.image_digest == IMAGE_ID
    assert result.stdout_tail == "2 failed, 28 passed\nwarn\n"
    assert result.report_json == fake.report
    assert not (tmp_path / ".bugaboo").exists()  # report consumed, workspace left clean
    assert fake.created is not None
    assert fake.created["Cmd"] == list(pytest_argv())


async def test_timeout_kills_and_removes(tmp_path: Path) -> None:
    fake = FakeDocker(hang=True)
    limits = LIMITS.model_copy(update={"timeout_s": 1})
    async with _runner(fake, limits) as runner:
        result = await runner.run(tmp_path, ("sleep", "999"))
    assert result.timed_out
    assert result.exit_code == -1
    assert any(c.endswith("/kill") for c in fake.calls)
    assert fake.calls[-1].startswith("DELETE")


async def test_container_is_removed_even_when_start_fails(tmp_path: Path) -> None:
    fake = FakeDocker(fail_start=True)
    async with _runner(fake) as runner:
        with pytest.raises(SandboxError, match="start"):
            await runner.run(tmp_path, ("true",))
    assert fake.calls[-1].startswith("DELETE")


async def test_docker_unreachable_is_a_sandbox_error(tmp_path: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    runner = DockerSandboxRunner(LIMITS, "tcp://x:2375", transport=httpx.MockTransport(down))
    async with runner:
        with pytest.raises(SandboxError, match="ConnectError"):
            await runner.run(tmp_path, ("true",))


def test_demux_logs() -> None:
    assert demux_logs(frame(b"out") + frame(b"err", 2) + b"\x01\x00") == b"outerr"


# -- pytest report --------------------------------------------------------------------------


def test_pytest_argv_writes_report_into_workspace() -> None:
    argv = pytest_argv(("tests/test_tax.py::test_a",))
    assert argv[:3] == ("python", "-m", "pytest")
    assert "--json-report-file=/workspace/.bugaboo/pytest-report.json" in argv
    assert argv[-1] == "tests/test_tax.py::test_a"


def test_parse_report_buckets_outcomes() -> None:
    doc = {
        "exitcode": 1,
        "tests": [
            {"nodeid": "t.py::a", "outcome": "passed"},
            {"nodeid": "t.py::b", "outcome": "failed"},
            {"nodeid": "t.py::c", "outcome": "error"},
            {"nodeid": "t.py::d", "outcome": "skipped"},
        ],
        "collectors": [
            {"nodeid": "", "outcome": "passed"},
            {"nodeid": "u.py", "outcome": "failed"},
        ],
    }
    out = parse_report(json.dumps(doc))
    assert out.passed == {"t.py::a"}
    assert out.failed == {"t.py::b", "t.py::c"}
    assert out.skipped == {"t.py::d"}
    assert out.collection_errors == {"u.py"}
    assert not out.green


def test_parse_report_rejects_non_json() -> None:
    with pytest.raises(ValueError, match="JSON"):
        parse_report("<html>")
