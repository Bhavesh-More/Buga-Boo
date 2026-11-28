"""The seeded repo behaves as the scenarios claim: main is green, each patch breaks exactly the
tests its manifest lists, and the holdout suite passes on main."""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

SEED = Path(__file__).resolve().parents[2] / "seed"
GIT = shutil.which("git")


def _copy_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "invoicekit"
    shutil.copytree(SEED / "invoicekit", repo, ignore=shutil.ignore_patterns("__pycache__"))
    return repo


def _pytest(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(repo), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _failed_ids(output: str) -> set[str]:
    return {line.split()[1] for line in output.splitlines() if line.startswith("FAILED ")}


def test_main_is_green(tmp_path: Path) -> None:
    result = _pytest(_copy_repo(tmp_path))
    assert result.returncode == 0, result.stdout


def test_holdout_passes_on_main(tmp_path: Path) -> None:
    repo = _copy_repo(tmp_path)
    result = _pytest(repo, str(SEED / "holdout" / "invoicekit"))
    assert result.returncode == 0, result.stdout


@pytest.mark.skipif(GIT is None, reason="git not installed")
@pytest.mark.parametrize(
    "patch", sorted((SEED / "scenarios").glob("*.patch")), ids=lambda p: p.stem
)
def test_scenario_breaks_exactly_its_listed_tests(tmp_path: Path, patch: Path) -> None:
    assert GIT is not None
    manifest = tomllib.loads(patch.with_suffix(".toml").read_text(encoding="utf-8"))
    repo = _copy_repo(tmp_path)
    subprocess.run([GIT, "init", "-q"], cwd=repo, check=True)
    if "base_patch" in manifest:  # the PR's base branch is already broken (S20)
        subprocess.run(
            [GIT, "apply", str(patch.parent / manifest["base_patch"])], cwd=repo, check=True
        )
    subprocess.run([GIT, "apply", str(patch)], cwd=repo, check=True)
    result = _pytest(repo)
    assert _failed_ids(result.stdout) == set(manifest["failing_tests"]), result.stdout
