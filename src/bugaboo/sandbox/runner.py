"""Start one capped, network-less container per test run through the Docker socket proxy.

Build plan: "Technical architecture" (Sandbox: ``--network none``, no secrets, CPU, memory and
time caps) and WOW feature 4 (``docker kill`` on stop). The worker reaches Docker only through
``docker-socket-proxy``; it never mounts the raw socket.

The proxy filters by API section, not by request body, so every isolation flag is set here,
in ``container_spec``, and asserted by ``tests/unit/test_sandbox_flags.py`` (SANDBOX_ISOLATION).
Talks to the Docker Engine API directly with httpx: async, exact control of the create body,
and testable with a mock transport.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from bugaboo.config import Settings
from bugaboo.log import get_logger

log = get_logger(__name__)

DOCKER_API = "v1.47"  # first version with mount sub-paths is 1.45; the daemon here is 1.52
WORKDIR = "/workspace"
REPORT_DIR = ".bugaboo"
REPORT_FILE = "pytest-report.json"
STDOUT_TAIL_BYTES = 64_000
MAX_LOG_BYTES = 5_000_000
LABEL_SANDBOX = "bugaboo.sandbox"
LABEL_RUN = "bugaboo.run_id"
# The only environment a sandbox gets. Nothing from the host or the worker is passed through.
SANDBOX_ENV = (
    "HOME=/tmp",
    "PYTHONDONTWRITEBYTECODE=1",
    "PYTHONUNBUFFERED=1",
    f"PYTHONPATH={WORKDIR}",
)
NODE_ENV = ("NODE_ENV=test", "CI=1")
NODE_COMMANDS = frozenset({"bb-node-test", "bb-node-install"})  # also in sandbox/lang.py
INSTALL_COMMAND = "bb-node-install"
INSTALL_TIMEOUT_S = 600.0
INSTALL_TMPFS = "rw,nosuid,nodev,size=1g"  # npm/pnpm caches; no noexec needed (no scripts run)
_MEMORY_RE = re.compile(r"^(\d+)([kmg]?)b?$", re.IGNORECASE)
_MEMORY_UNIT = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
HTTP_NOT_FOUND = 404
HTTP_NOT_MODIFIED = 304


class SandboxError(RuntimeError):
    """The sandbox could not be created or run (infrastructure, not a test failure)."""


class SandboxLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    image: str
    node_image: str = "bugaboo-sandbox-node:0.1.0"
    install_memory: str = "3g"  # package managers need more than a test run
    cpus: float
    memory: str
    timeout_s: int
    network: str = "none"
    read_only_root: bool = True
    pids_limit: int = 256
    user: str = "10001:10001"

    @classmethod
    def from_settings(cls, s: Settings) -> SandboxLimits:
        return cls(
            image=s.sandbox_image,
            node_image=s.sandbox_node_image,
            install_memory=s.sandbox_install_memory,
            cpus=s.sandbox_cpus,
            memory=s.sandbox_memory,
            timeout_s=s.sandbox_timeout_s,
            network=s.sandbox_network,
            pids_limit=s.sandbox_pids_limit,
            user=s.sandbox_user,
        )


class SandboxResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    exit_code: int
    timed_out: bool
    stdout_sha256: str
    stdout_tail: str
    report_json: str | None
    container_id: str
    image_digest: str
    duration_s: float


class SandboxRunner(Protocol):
    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult: ...

    async def kill(self, container_id: str) -> None: ...

    async def kill_run(self, run_id: str) -> int:
        """Kill switch: kill every live container of a run. Returns how many."""
        ...


def parse_memory(value: str) -> int:
    """``"1g"`` -> bytes. Accepts plain bytes and k/m/g suffixes (optionally with ``b``)."""
    match = _MEMORY_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"invalid memory limit: {value!r}")
    return int(match.group(1)) * _MEMORY_UNIT[match.group(2).lower()]


def workspace_mount(workspace: Path, volume: str, volume_root: Path) -> dict[str, Any]:
    """Mount only this workspace at /workspace.

    With ``volume`` set (compose), the workspace lives inside that named volume and is mounted
    with a sub-path, so the sandbox cannot see other workspaces, traces or the database. Without
    it (worker on the host), the absolute path is bind-mounted.
    """
    if volume:
        try:
            sub = workspace.resolve().relative_to(volume_root.resolve())
        except ValueError as exc:
            raise SandboxError(f"workspace {workspace} is not under {volume_root}") from exc
        if not sub.parts:
            raise SandboxError("refusing to mount the whole volume into a sandbox")
        return {
            "Type": "volume",
            "Source": volume,
            "Target": WORKDIR,
            "ReadOnly": False,
            "VolumeOptions": {"Subpath": sub.as_posix(), "NoCopy": True},
        }
    return {
        "Type": "bind",
        "Source": str(workspace.resolve()),
        "Target": WORKDIR,
        "ReadOnly": False,
    }


def image_for(limits: SandboxLimits, argv: tuple[str, ...]) -> str:
    """The Node image for the Node test wrapper, the Python image for everything else."""
    return limits.node_image if argv and argv[0] in NODE_COMMANDS else limits.image


def container_spec(
    limits: SandboxLimits, argv: tuple[str, ...], mount: dict[str, Any], run_id: str
) -> dict[str, Any]:
    """The full create-container body. Every isolation guarantee is visible here."""
    if limits.network != "none":
        raise SandboxError("sandbox network must be 'none'")
    is_node = bool(argv) and argv[0] in NODE_COMMANDS
    return {
        "Image": image_for(limits, argv),
        "Cmd": list(argv),
        "WorkingDir": WORKDIR,
        "User": limits.user,
        "Env": [*SANDBOX_ENV, *(NODE_ENV if is_node else ())],
        "NetworkDisabled": True,
        "AttachStdin": False,
        "OpenStdin": False,
        "Tty": False,
        "Labels": {LABEL_SANDBOX: "1", LABEL_RUN: run_id},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": limits.read_only_root,
            "Mounts": [mount],
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=64m"},  # noqa: S108 - in-container
            "NanoCpus": int(limits.cpus * 1_000_000_000),
            "Memory": parse_memory(limits.memory),
            "MemorySwap": parse_memory(limits.memory),  # no swap beyond the memory cap
            "PidsLimit": limits.pids_limit,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Privileged": False,
            "IpcMode": "private",
            "PidMode": "",
            "AutoRemove": False,
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "5m"}},
        },
    }


def install_spec(limits: SandboxLimits, mount: dict[str, Any], run_id: str) -> dict[str, Any]:
    """Dependency install for a Node repository: the one container that has a network.

    It runs before any project code, installs from the lockfile with ``--ignore-scripts`` (no
    package script ever runs), holds no secrets, and has the same caps, read-only root and
    dropped capabilities as a test container. Its only writable places are the workspace mount
    and a tmpfs.
    """
    spec = container_spec(limits, (INSTALL_COMMAND,), mount, run_id)
    spec["HostConfig"]["Memory"] = spec["HostConfig"]["MemorySwap"] = parse_memory(
        limits.install_memory
    )
    spec["NetworkDisabled"] = False
    spec["HostConfig"]["NetworkMode"] = "bridge"
    spec["HostConfig"]["Tmpfs"] = {"/tmp": INSTALL_TMPFS}  # noqa: S108 - in-container
    spec["Labels"] = {**spec["Labels"], "bugaboo.install": "1"}
    return spec


def demux_logs(raw: bytes) -> bytes:
    """Docker's multiplexed log stream (8-byte frame headers, no TTY) -> stdout+stderr bytes."""
    out = bytearray()
    i = 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        out += raw[i + 8 : i + 8 + size]
        i += 8 + size
    return bytes(out)


def docker_transport(docker_host: str) -> tuple[str, httpx.AsyncHTTPTransport]:
    """``tcp://host:port`` (the proxy) or ``unix:///path`` (host mode) -> base URL + transport."""
    if docker_host.startswith("unix://"):
        return "http://docker", httpx.AsyncHTTPTransport(uds=docker_host.removeprefix("unix://"))
    if docker_host.startswith(("tcp://", "http://")):
        host = docker_host.split("://", 1)[1]
        return f"http://{host}", httpx.AsyncHTTPTransport()
    raise ValueError(f"unsupported docker host: {docker_host!r}")


class DockerSandboxRunner:
    """Real runner. The workspace is the only writable mount; no host env is passed in."""

    def __init__(
        self,
        limits: SandboxLimits,
        docker_host: str,
        *,
        volume: str = "",
        volume_root: Path = Path("/data"),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.limits = limits
        self.docker_host = docker_host
        self.volume = volume
        self.volume_root = volume_root
        base, default_transport = docker_transport(docker_host)
        self._http = httpx.AsyncClient(
            base_url=f"{base}/{DOCKER_API}",
            transport=transport or default_transport,
            timeout=httpx.Timeout(30.0),
        )
        self.active: dict[str, set[str]] = {}  # run_id -> live container IDs (for the kill switch)

    @classmethod
    def from_settings(cls, s: Settings) -> DockerSandboxRunner:
        return cls(
            SandboxLimits.from_settings(s),
            s.sandbox_docker_host,
            volume=s.sandbox_volume,
            volume_root=s.sandbox_volume_root,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> DockerSandboxRunner:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise SandboxError(f"docker {method} {path}: {type(exc).__name__}") from exc
        if resp.status_code >= 400:  # noqa: PLR2004
            raise SandboxError(f"docker {method} {path}: HTTP {resp.status_code} {resp.text[:200]}")
        return resp

    async def image_digest(self, image: str | None = None) -> str:
        """Image ID (sha256) of a sandbox image, recorded in the proof bundle."""
        image = image or self.limits.image
        resp = await self._call("GET", f"/images/{image}/json")
        image_id = resp.json().get("Id")
        if not isinstance(image_id, str):
            raise SandboxError(f"image {image} has no Id")
        return image_id

    def _read_report(self, workspace: Path) -> str | None:
        """Read and remove the report, then the report dir, so the workspace diff stays clean."""
        path = workspace / REPORT_DIR / REPORT_FILE
        try:
            text: str | None = path.read_text(encoding="utf-8")
        except OSError:
            text = None
        path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # not empty (tests wrote there) or already gone
            path.parent.rmdir()
        return text

    async def _wait(self, container_id: str, timeout_s: float | None = None) -> tuple[int, bool]:
        try:
            resp = await asyncio.wait_for(
                self._call("POST", f"/containers/{container_id}/wait", timeout=None),
                timeout=timeout_s or self.limits.timeout_s,
            )
        except TimeoutError:
            await self.kill(container_id)
            return -1, True
        return int(resp.json().get("StatusCode", -1)), False

    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult:
        """Create, start, wait (with a wall-clock cap), collect logs, always remove."""
        started = time.monotonic()
        digest = await self.image_digest(image_for(self.limits, argv))
        (workspace / REPORT_DIR).mkdir(parents=True, exist_ok=True)
        mount = workspace_mount(workspace, self.volume, self.volume_root)
        spec = container_spec(self.limits, argv, mount, run_id)
        return await self._execute(workspace, spec, digest=digest, started=started, run_id=run_id)

    async def install_deps(self, workspace: Path, *, run_id: str = "") -> SandboxResult:
        """Install a Node repository's locked dependencies (see ``install_spec``)."""
        started = time.monotonic()
        digest = await self.image_digest(self.limits.node_image)
        mount = workspace_mount(workspace, self.volume, self.volume_root)
        spec = install_spec(self.limits, mount, run_id)
        return await self._execute(
            workspace,
            spec,
            digest=digest,
            started=started,
            run_id=run_id,
            timeout_s=INSTALL_TIMEOUT_S,
        )

    async def _execute(
        self,
        workspace: Path,
        spec: dict[str, Any],
        *,
        digest: str,
        started: float,
        run_id: str,
        timeout_s: float | None = None,
    ) -> SandboxResult:
        name = f"bb-sbx-{uuid.uuid4().hex[:12]}"
        create = asyncio.ensure_future(
            self._call("POST", "/containers/create", params={"name": name}, json=spec)
        )
        try:
            created = await asyncio.shield(create)
        except asyncio.CancelledError:
            # Killed while Docker was creating it: the container may exist although we never
            # saw its ID. Finish the create, then remove it, so a kill never leaves one behind.
            with contextlib.suppress(SandboxError):
                orphan = await create
                await asyncio.shield(self._remove(str(orphan.json()["Id"])))
            raise
        container_id = str(created.json()["Id"])
        log.info("sandbox.created", container=container_id[:12], run_id=run_id, image=digest[:19])
        self.active.setdefault(run_id, set()).add(container_id)
        try:
            await self._call("POST", f"/containers/{container_id}/start")
            exit_code, timed_out = await self._wait(container_id, timeout_s)
            logs = await self._call(
                "GET", f"/containers/{container_id}/logs", params={"stdout": 1, "stderr": 1}
            )
            output = demux_logs(logs.content[:MAX_LOG_BYTES])
        finally:
            self.active.get(run_id, set()).discard(container_id)
            await asyncio.shield(self._remove(container_id))  # even when the run is cancelled
        result = SandboxResult(
            exit_code=exit_code,
            timed_out=timed_out,
            stdout_sha256=hashlib.sha256(output).hexdigest(),
            stdout_tail=output[-STDOUT_TAIL_BYTES:].decode("utf-8", "replace"),
            report_json=self._read_report(workspace),
            container_id=container_id,
            image_digest=digest,
            duration_s=round(time.monotonic() - started, 3),
        )
        log.info(
            "sandbox.finished",
            container=container_id[:12],
            exit_code=exit_code,
            timed_out=timed_out,
            duration_s=result.duration_s,
        )
        return result

    async def _remove(self, container_id: str) -> None:
        try:
            await self._call("DELETE", f"/containers/{container_id}", params={"force": "true"})
        except SandboxError as exc:
            log.warning("sandbox.remove_failed", container=container_id[:12], error=str(exc))

    async def _labelled(self, run_id: str) -> set[str]:
        """Every container (any state) labelled with this run: also ones created mid-kill."""
        filters = json.dumps({"label": [f"{LABEL_RUN}={run_id}"]})
        try:
            resp = await self._call(
                "GET", "/containers/json", params={"all": "1", "filters": filters}
            )
        except SandboxError as exc:
            log.warning("sandbox.list_failed", run_id=run_id, error=str(exc))
            return set()
        return {str(c["Id"]) for c in resp.json() if isinstance(c, dict) and "Id" in c}

    async def kill_run(self, run_id: str) -> int:
        """Kill switch: kill and remove every container of a run (tracked or labelled)."""
        ids = self.active.pop(run_id, set()) | await self._labelled(run_id)
        for container_id in sorted(ids):
            try:
                await self.kill(container_id)
            except SandboxError as exc:
                log.warning("sandbox.kill_failed", container=container_id[:12], error=str(exc))
            await self._remove(container_id)
        return len(ids)

    async def kill(self, container_id: str) -> None:
        """Kill one sandbox container. 404/304 (already gone or stopped) is fine.

        Used for the wall-clock timeout now; the kill switch (C20) reuses it.
        """
        try:
            resp = await self._http.post(f"/containers/{container_id}/kill")
        except httpx.HTTPError as exc:
            raise SandboxError(f"docker kill {container_id[:12]}: {type(exc).__name__}") from exc
        if resp.status_code not in {204, HTTP_NOT_MODIFIED, HTTP_NOT_FOUND, 409}:
            raise SandboxError(f"docker kill {container_id[:12]}: HTTP {resp.status_code}")
        log.warning("sandbox.killed", container=container_id[:12])
