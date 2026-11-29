"""DECIDER_CAUTION_ONLY (D-001): the local decider may only add caution, and is walled off."""

from __future__ import annotations

import ast
import itertools
import re
import tomllib
from pathlib import Path

import pytest

from bugaboo.core.caution import Caution
from bugaboo.decisions.merge import merge
from bugaboo.gateway.rules import RuleId

pytestmark = pytest.mark.policy

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "bugaboo"


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def _violations(folder: str, banned: tuple[str, ...]) -> list[str]:
    bad = []
    for path in sorted((SRC / folder).glob("*.py")):
        for name in _imports(path):
            if any(name == b or name.startswith(b + ".") for b in banned):
                bad.append(f"{path.name} imports {name}")
    return bad


def test_rule_id_exists() -> None:
    assert RuleId.DECIDER_CAUTION_ONLY.value == "DECIDER_CAUTION_ONLY"


def test_d001_merge_never_lowers() -> None:
    for rules, decider in itertools.product(Caution, Caution):
        assert merge(rules, decider) >= rules
        assert merge(rules, decider) == max(rules, decider)
    for rules in Caution:
        assert merge(rules, None) == rules


def test_gateway_never_imports_the_decision_layer() -> None:
    assert _violations("gateway", ("bugaboo.decisions", "bugaboo.decider")) == []


def test_decision_layer_cannot_reach_the_forge_or_gateway() -> None:
    walls = (
        "bugaboo.gateway",
        "bugaboo.forge",
        "bugaboo.pipeline",
        "bugaboo.kill",
        "bugaboo.llm",
    )
    assert _violations("decisions", walls) == []
    assert _violations("decider", (*walls, "bugaboo.config", "bugaboo.decisions")) == []


def test_decider_service_holds_no_settings_or_secrets() -> None:
    for path in (SRC / "decider").glob("*.py"):
        text = path.read_text()
        assert "os.environ" not in text, path.name
        assert "getenv" not in text, path.name


def test_decider_extra_has_no_torch() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    extras = project["optional-dependencies"]
    assert {"decider", "decider-build"} <= set(extras)
    banned = re.compile(r"^(torch|transformers|optimum)\b", re.I)
    for name in ("decider", "decider-build"):
        assert not [d for d in extras[name] if banned.match(d)]


def _compose_block(name: str) -> str:
    """The text of one top-level service (or network) block in docker-compose.yml."""
    text = (ROOT / "docker-compose.yml").read_text()
    section = "services:" if name != "network:decider" else "networks:"
    key = name.removeprefix("network:")
    start = text.index(f"\n{section}\n")
    body = text[start + len(section) + 2 :]
    match = re.search(rf"^  {re.escape(key)}:\n((?:    .*\n|\n)+?)(?=^  \S|^\S|\Z)", body, re.M)
    assert match, f"{key} not found under {section}"
    return match.group(1)


def test_compose_decider_is_internal_only() -> None:
    block = _compose_block("decider")
    assert re.search(r"^    networks: \[decider\]$", block, re.M)
    for forbidden in ("env_file", "volumes:", "ports:", "network_mode", "environment:"):
        assert forbidden not in block, forbidden
    assert "profiles: [decider]" in block
    assert "read_only: true" in block
    net = _compose_block("network:decider")
    assert "internal: true" in net
    assert "name: bugaboo-decider" in net


def test_compose_worker_reaches_the_decider_without_a_hard_dependency() -> None:
    worker = _compose_block("worker")
    assert "networks: [bugaboo, dockerctl, decider]" in worker
    assert "DECIDER: ${DECIDER:-off}" in worker
    depends = worker.split("depends_on:")[1].split("healthcheck:")[0]
    assert "decider" not in depends  # optional: the worker falls back to the rules


def test_decider_image_tags_are_pinned() -> None:
    text = (ROOT / "docker" / "decider" / "Dockerfile").read_text()
    for line in text.splitlines():
        if line.startswith("FROM "):
            assert "latest" not in line
            assert ":" in line.split()[1]
    assert "ghcr.io/astral-sh/uv:0.11.23" in text
