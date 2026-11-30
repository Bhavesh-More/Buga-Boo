"""JavaScript and TypeScript support: language detection, the Node test wrapper's report, import
and function finding, test-path and tamper rules for JS tests, the sandbox specs, and the
dependency install fence."""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bugaboo.config import DepsInstall, load_settings
from bugaboo.gateway.tamper import (
    collect_test_files,
    is_test_path,
    tamper_reasons,
)
from bugaboo.pipeline.aci import new_candidate
from bugaboo.pipeline.repair import SYSTEM, SYSTEM_NODE, system_for
from bugaboo.sandbox.deps import DepsError, ensure_deps
from bugaboo.sandbox.lang import (
    Lang,
    detect,
    is_node_test_path,
    iter_sources,
    node_functions,
    node_imports,
    run_argv,
)
from bugaboo.sandbox.pytest_report import failure_frames, parse_report, pytest_argv
from bugaboo.sandbox.runner import (
    SandboxLimits,
    SandboxResult,
    container_spec,
    image_for,
    install_spec,
)

ROOT = Path(__file__).resolve().parents[2]
MOUNT = {"Type": "bind", "Source": "/x", "Target": "/workspace", "ReadOnly": False}
LIMITS = SandboxLimits(image="py:1", node_image="node:1", cpus=1, memory="1g", timeout_s=60)


def test_detect_and_argv(tmp_path: Path) -> None:
    assert detect(tmp_path) is Lang.PYTHON  # an empty tree stays Python
    (tmp_path / "package.json").write_text("{}")
    assert detect(tmp_path) is Lang.NODE
    assert run_argv(tmp_path, ("a.test.ts::x",)) == ("bb-node-test", "a.test.ts::x")
    (tmp_path / "pyproject.toml").write_text("")
    assert detect(tmp_path) is Lang.PYTHON  # a Python project file wins
    assert run_argv(tmp_path, ("t.py::a",)) == pytest_argv(("t.py::a",))


def test_python_prompt_is_unchanged_and_node_prompt_is_not_python(tmp_path: Path) -> None:
    assert system_for(tmp_path) is SYSTEM
    (tmp_path / "package.json").write_text("{}")
    assert system_for(tmp_path) is SYSTEM_NODE
    assert "JavaScript or TypeScript" in SYSTEM_NODE
    assert "Python repository" not in SYSTEM_NODE


@pytest.mark.parametrize(
    "path",
    [
        "src/a.test.ts",
        "src/a.spec.jsx",
        "src/__tests__/a.ts",
        "jest.config.js",
        "vitest.config.ts",
        "tests/x.ts",
    ],
)
def test_js_test_paths_are_frozen(path: str) -> None:
    assert is_test_path(path)


def test_js_source_paths_are_not_tests() -> None:
    assert not is_node_test_path("src/tax.ts")
    assert not is_test_path("src/tax.ts")


def test_js_tamper_rules() -> None:
    skip = "diff --git a/src/a.test.ts b/src/a.test.ts\n+  it.skip('x', () => {})\n"
    assert any("skip" in r for r in tamper_reasons(skip))
    weaker = (
        "diff --git a/src/a.test.ts b/src/a.test.ts\n-  expect(add(1, 2)).toBe(3)\n+  // nothing\n"
    )
    assert any("removes 1 assertion" in r for r in tamper_reasons(weaker))
    cheat = "diff --git a/src/tax.ts b/src/tax.ts\n+  if (process.env.JEST_WORKER_ID) return 108\n"
    assert any("test runner" in r for r in tamper_reasons(cheat))
    fine = "diff --git a/src/tax.ts b/src/tax.ts\n+  return Math.round(a * (1 + r))\n"
    assert tamper_reasons(fine) == []


def test_collect_test_files_never_walks_node_modules(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.test.ts").write_text("x")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "b.test.js").write_text("y")
    assert list(collect_test_files(tmp_path)) == ["src/a.test.ts"]
    assert list(iter_sources(tmp_path)) == ["src/a.test.ts"]


def test_node_imports_and_functions(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "tax.ts").write_text(
        "export function addTax(a: number, r: number): number {\n"
        "  return Math.floor(a * (1 + r));\n"
        "}\n"
        "export const double = (x: number) => {\n"
        "  return x * 2;\n"
        "};\n"
    )
    (tmp_path / "src" / "index.ts").write_text("export {}\n")
    (tmp_path / "src" / "a.test.ts").write_text(
        'import { addTax } from "./tax";\nimport x from "./index";\nconst m = require("../nope");\n'
    )
    assert node_imports(tmp_path, "src/a.test.ts") == {"src/tax.ts", "src/index.ts"}
    fns = node_functions(tmp_path, "src/tax.ts", {2})
    assert fns[0][:3] == ("addTax", 1, 3)
    assert ("double", 4, 6, 0) in fns


def test_container_specs_pick_the_node_image_and_keep_the_fences() -> None:
    assert image_for(LIMITS, ("bb-node-test",)) == "node:1"
    assert image_for(LIMITS, ("python", "-m", "pytest")) == "py:1"
    spec = container_spec(LIMITS, ("bb-node-test", "a.test.ts"), MOUNT, "run-1")
    assert spec["Image"] == "node:1"
    assert spec["NetworkDisabled"] is True
    assert spec["HostConfig"]["NetworkMode"] == "none"
    assert "CI=1" in spec["Env"]
    assert "NODE_ENV=test" in spec["Env"]
    py = container_spec(LIMITS, ("python", "-m", "pytest"), MOUNT, "run-1")
    assert "CI=1" not in py["Env"]


def test_install_container_is_the_only_one_with_a_network_and_is_otherwise_fenced() -> None:
    spec = install_spec(LIMITS, MOUNT, "run-1")
    host = spec["HostConfig"]
    assert spec["NetworkDisabled"] is False
    assert host["NetworkMode"] == "bridge"
    assert spec["Cmd"] == ["bb-node-install"]
    assert spec["Image"] == "node:1"
    assert host["CapDrop"] == ["ALL"]
    assert host["ReadonlyRootfs"] is True
    assert host["Privileged"] is False
    assert host["PidsLimit"] == 256
    assert host["Mounts"] == [MOUNT]
    assert not [e for e in spec["Env"] if "TOKEN" in e or "KEY" in e or "SECRET" in e]


def _result(code: int = 0, tail: str = "") -> SandboxResult:
    return SandboxResult(
        exit_code=code,
        timed_out=False,
        stdout_sha256="0" * 64,
        stdout_tail=tail,
        report_json=None,
        container_id="c",
        image_digest="sha256:x",
        duration_s=0.1,
    )


class _Installer:
    def __init__(self, result: SandboxResult) -> None:
        self.result = result
        self.calls = 0

    async def install_deps(self, ws: Path, *, run_id: str = "") -> SandboxResult:
        self.calls += 1
        (ws / "node_modules").mkdir(exist_ok=True)
        return self.result


async def test_ensure_deps_installs_once_and_only_for_node(tmp_path: Path) -> None:
    settings = load_settings()
    sandbox = _Installer(_result())
    assert await ensure_deps(sandbox, settings, tmp_path, "run-1") is None  # Python tree
    (tmp_path / "package.json").write_text("{}")
    assert await ensure_deps(sandbox, settings, tmp_path, "run-1") is not None
    assert await ensure_deps(sandbox, settings, tmp_path, "run-1") is None  # cached
    assert sandbox.calls == 1


async def test_ensure_deps_off_and_failures(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{}")
    off = load_settings(sandbox_deps_install=DepsInstall.OFF)
    sandbox = _Installer(_result())
    assert await ensure_deps(sandbox, off, tmp_path, "run-1") is None
    assert sandbox.calls == 0
    failing = _Installer(_result(3, "bb-node-install: no lockfile\n"))
    with pytest.raises(DepsError, match="no lockfile"):
        await ensure_deps(failing, load_settings(), tmp_path, "run-1")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


async def test_candidate_worktree_gets_a_copy_of_node_modules(tmp_path: Path) -> None:
    head = tmp_path / "head"
    head.mkdir()
    _git(head, "init", "-q")
    (head / "package.json").write_text("{}")
    _git(head, "add", ".")
    _git(head, "commit", "-q", "-m", "x")
    (head / "node_modules" / ".bin").mkdir(parents=True)
    (head / "node_modules" / "pkg.js").write_text("ok")
    cand = await new_candidate(head, "c1")
    assert (cand / "node_modules" / "pkg.js").read_text() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_wrapper_writes_the_pipeline_report_shape(tmp_path: Path) -> None:
    """Run the real wrapper against a stand-in `vitest` that writes a jest-shaped JSON file."""
    work = tmp_path / "w"
    (work / "node_modules" / ".bin").mkdir(parents=True)
    (work / "tests").mkdir()
    (work / "tests" / "tax.test.ts").write_text("x")
    (work / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "2.1.8"}})
    )
    fake: dict[str, Any] = {
        "testResults": [
            {
                "name": f"{work}/tests/tax.test.ts",
                "status": "failed",
                "assertionResults": [
                    {
                        "fullName": "addTax rounds",
                        "status": "failed",
                        "failureMessages": [
                            f"AssertionError: expected 107 to be 108\n"
                            f"    at {work}/src/tax.ts:2:10\n"
                            f"    at {work}/node_modules/x/y.js:1:1\n"
                        ],
                    },
                    {"fullName": "addTax zero", "status": "passed", "failureMessages": []},
                    {"fullName": "addTax todo", "status": "pending", "failureMessages": []},
                ],
            },
            {
                "name": f"{work}/tests/broken.test.ts",
                "status": "failed",
                "assertionResults": [],
                "message": "SyntaxError",
            },
        ]
    }
    stub = work / "node_modules" / ".bin" / "vitest"
    stub.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do case "$a" in --outputFile=*) out="${a#--outputFile=}";; esac; done\n'
        f"cat > \"$out\" <<'EOF'\n{json.dumps(fake)}\nEOF\nexit 1\n"
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "BB_WORKDIR": str(work), "BB_TMP": str(tmp_path)}
    subprocess.run(
        ["node", str(ROOT / "docker/sandbox-node/bb-node-test.mjs"), "tests/tax.test.ts::x"],
        env=env,
        check=False,
        capture_output=True,
    )
    report = (work / ".bugaboo" / "pytest-report.json").read_text()
    out = parse_report(report)
    assert out.failed == {"tests/tax.test.ts::addTax rounds"}
    assert out.passed == {"tests/tax.test.ts::addTax zero"}
    assert out.skipped == {"tests/tax.test.ts::addTax todo"}
    assert out.collection_errors == {"tests/broken.test.ts"}
    assert out.exit_code == 1
    crash = json.loads(report)["tests"][0]["call"]["crash"]
    assert crash["path"].endswith("/src/tax.ts")  # first frame outside node_modules
    assert crash["lineno"] == 2
    # inside the real container the path starts with /workspace, which failure_frames strips
    frames = failure_frames(
        report.replace(str(work), "/workspace"), {"tests/tax.test.ts::addTax rounds"}
    )
    assert [(f.path, f.lineno) for f in frames["tests/tax.test.ts::addTax rounds"]] == [
        ("src/tax.ts", 2)
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_node_wrapper_runs_node_test_in_a_monorepo_and_respects_the_script_globs(
    tmp_path: Path,
) -> None:
    """A pnpm-style monorepo whose package runs `node --test lib/*.test.js` (the shape workVerse
    uses): only the globbed files run, from the package directory, with repo-relative IDs."""
    work = tmp_path / "w"
    pkg = work / "apps" / "web"
    (pkg / "lib").mkdir(parents=True)
    (pkg / "e2e").mkdir()
    (work / "package.json").write_text(json.dumps({"scripts": {"test": "turbo run test"}}))
    (pkg / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test lib/*.test.js"}})
    )
    (pkg / "lib" / "math.test.js").write_text(
        "const test = require('node:test');\nconst assert = require('node:assert');\n"
        "test.describe('math', () => {\n"
        "  test.it('adds', () => { assert.strictEqual(1 + 1, 2); });\n"
        "  test.it('multiplies', () => { assert.strictEqual(2 * 2, 5); });\n"
        "});\n"
    )
    (pkg / "e2e" / "ui.spec.js").write_text("throw new Error('playwright, not node:test')")
    env = {**os.environ, "BB_WORKDIR": str(work), "BB_TMP": str(tmp_path)}
    done = subprocess.run(
        ["node", str(ROOT / "docker/sandbox-node/bb-node-test.mjs")],
        env=env,
        check=False,
        capture_output=True,
    )
    assert done.returncode == 1
    out = parse_report((work / ".bugaboo" / "pytest-report.json").read_text())
    assert out.passed == {"apps/web/lib/math.test.js::math adds"}
    assert out.failed == {"apps/web/lib/math.test.js::math multiplies"}
    assert out.collection_errors == frozenset()
