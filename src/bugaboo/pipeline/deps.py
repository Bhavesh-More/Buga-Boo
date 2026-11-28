"""What the pipeline stages may use. Built once per worker; passed into ``build_graph``.

Build plan: "Technical architecture" (the worker holds read-only forge access and proposes
actions; it never holds the forge token — writes go through the gateway, C11).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugaboo.config import Settings
from bugaboo.forge.client import ForgeReader
from bugaboo.llm.client import LLMClient


@dataclass(frozen=True)
class Deps:
    settings: Settings
    forge: ForgeReader
    llm: LLMClient
    trace_dir: Path
    extra: dict[str, Any] = field(default_factory=dict)
