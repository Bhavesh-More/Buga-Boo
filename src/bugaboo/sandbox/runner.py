"""Start one capped, network-less container per candidate through the Docker socket proxy.

Build plan: "Technical architecture" (Sandbox: ``--network none``, no secrets, CPU, memory and
time caps) and WOW feature 4 (``docker kill`` on stop). The worker reaches Docker only through
``docker-socket-proxy``; it never mounts the raw socket.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class SandboxLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    image: str
    cpus: float
    memory: str
    timeout_s: int
    network: str = "none"
    read_only_root: bool = True


class SandboxResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    exit_code: int
    timed_out: bool
    stdout_sha256: str
    report_json: str | None
    container_id: str
    image_digest: str


class SandboxRunner(Protocol):
    async def run(self, workspace: Path, argv: tuple[str, ...]) -> SandboxResult: ...

    async def kill(self, container_id: str) -> None: ...


class DockerSandboxRunner:
    """Real runner. Workspace is the only writable mount; no env vars are passed in."""

    def __init__(self, limits: SandboxLimits, docker_host: str) -> None:
        self.limits = limits
        self.docker_host = docker_host

    async def run(self, workspace: Path, argv: tuple[str, ...]) -> SandboxResult:
        raise NotImplementedError("TODO(C05)")

    async def kill(self, container_id: str) -> None:
        raise NotImplementedError("TODO(C20)")
