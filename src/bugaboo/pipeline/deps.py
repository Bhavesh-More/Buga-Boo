"""What the pipeline stages may use. Built once per worker; passed into ``build_graph``.

Build plan: "Technical architecture" (the worker holds read-only forge access and proposes
actions; it never holds the forge token — writes go through the gateway, C11).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugaboo.config import Settings
from bugaboo.decisions.provider import DecisionProvider
from bugaboo.forge.client import ForgeReader
from bugaboo.gateway.client import GatewayPort
from bugaboo.kill.auto import AutoStop
from bugaboo.kill.switch import KillStore
from bugaboo.llm.client import LLMClient
from bugaboo.sandbox.runner import SandboxRunner
from bugaboo.sandbox.workspace import Workspaces
from bugaboo.tools.research import ResearchPort


@dataclass(frozen=True)
class Deps:
    settings: Settings
    forge: ForgeReader
    llm: LLMClient
    trace_dir: Path
    sandbox: SandboxRunner | None = None
    workspaces: Workspaces | None = None
    gateway: GatewayPort | None = None
    kill: KillStore | None = None  # stage boundaries wait while paused
    decider: DecisionProvider | None = None  # optional second opinion; may only add caution
    auto_stop: AutoStop | None = None  # K-003: stop this run when the sandbox layer rejects
    research: ResearchPort | None = None  # optional Treg lookup, asked through the api
    extra: dict[str, Any] = field(default_factory=dict)
