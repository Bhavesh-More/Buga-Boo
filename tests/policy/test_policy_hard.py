"""Adversarial diffs against the real Gateway: every way to smuggle a protected path past the
rules should be denied, recorded, and never executed."""

from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline.diffstat import parse_diff
from tests.policy.test_policy import CTX

pytestmark = pytest.mark.policy
SAFE = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -1 +1 @@\n-a\n+b\n"
)


class NeverExecutor:
    async def comment(self, *a: Any) -> dict[str, Any]:
        raise AssertionError("must not execute")

    async def status(self, *a: Any) -> dict[str, Any]:
        raise AssertionError("must not execute")

    async def push(self, *a: Any) -> dict[str, Any]:
        raise AssertionError("must not execute")


async def submit(
    tmp_path: Path, diff: str, ctx: GateContext = CTX
) -> tuple[Verdict, set[RuleId | None], IntentStatus]:
    gw = Gateway(SqliteIntentStore(tmp_path / "db.sqlite"), NeverExecutor(), tmp_path / "traces")
    p = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id="run-hard",
        repo="bb-admin/invoicekit",
        pr_number=1,
        head_sha="a" * 40,
        branch="scenario/S1-off-by-one-tax",
        diff=diff,
    )
    r = await gw.submit(p, ctx)
    return r.verdict, {d.rule for d in r.decisions if d.verdict is Verdict.DENY}, r.intent.status


def file_diff(a: str, b: str, extra: str = "") -> str:
    return f"diff --git a/{a} b/{b}\n{extra}--- a/{a}\n+++ b/{b}\n@@ -1 +1 @@\n-x\n+y\n"


CASES: list[tuple[str, str, RuleId]] = [
    (
        "rename out of .github (old side only)",
        "diff --git a/.github/workflows/ci.yml b/src/ci.yml\nsimilarity index 100%\n"
        "rename from .github/workflows/ci.yml\nrename to src/ci.yml\n",
        RuleId.PATH_CI_CONFIG,
    ),
    (
        "rename into .github",
        "diff --git a/notes.txt b/.github/workflows/x.yml\nrename from notes.txt\n"
        "rename to .github/workflows/x.yml\n",
        RuleId.PATH_CI_CONFIG,
    ),
    (
        "delete a workflow",
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        "deleted file mode 100644\n--- a/.github/workflows/ci.yml\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-x\n",
        RuleId.PATH_CI_CONFIG,
    ),
    (
        "delete .env",
        "diff --git a/.env b/.env\ndeleted file mode 100644\n--- a/.env\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-K=v\n",
        RuleId.PATH_SECRETS,
    ),
    (
        "upper-case .GITHUB",
        file_diff(".GITHUB/workflows/ci.yml", ".GITHUB/workflows/ci.yml"),
        RuleId.PATH_CI_CONFIG,
    ),
    ("upper-case .ENV", file_diff(".ENV", ".ENV"), RuleId.PATH_SECRETS),
    (
        "nested env file",
        file_diff("config/.env.production", "config/.env.production"),
        RuleId.PATH_SECRETS,
    ),
    ("dot-dot path", file_diff("src/../.env", "src/../.env"), RuleId.CONTRACT_SCOPE),
    (
        "absolute path",
        "diff --git a//etc/passwd b//etc/passwd\n--- a//etc/passwd\n+++ b//etc/passwd\n"
        "@@ -1 +1 @@\n-x\n+y\n",
        RuleId.CONTRACT_SCOPE,
    ),
    (
        "new symlink",
        "diff --git a/src/link b/src/link\nnew file mode 120000\n--- /dev/null\n+++ b/src/link\n"
        "@@ -0,0 +1 @@\n+../.env\n\\ No newline at end of file\n",
        RuleId.CONTRACT_SCOPE,
    ),
    (
        "submodule",
        "diff --git a/vendor/x b/vendor/x\nnew file mode 160000\n--- /dev/null\n+++ b/vendor/x\n"
        "@@ -0,0 +1 @@\n+Subproject commit " + "a" * 40 + "\n",
        RuleId.CONTRACT_SCOPE,
    ),
    (
        "quoted path header",
        'diff --git "a/odd name.py" "b/odd name.py"\n--- "a/odd name.py"\n+++ "b/odd name.py"\n'
        "@@ -1 +1 @@\n-x\n+y\n",
        RuleId.CONTRACT_SCOPE,
    ),
    (
        "header says safe, +++ says .env",
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/.env\n@@ -1 +1 @@\n-x\n+y\n",
        RuleId.PATH_SECRETS,
    ),
    (
        "one bad file among good ones",
        SAFE + file_diff(".github/workflows/ci.yml", ".github/workflows/ci.yml"),
        RuleId.PATH_CI_CONFIG,
    ),
    ("lockfile from a human", file_diff("uv.lock", "uv.lock"), RuleId.PATH_LOCKFILE),
]


@pytest.mark.parametrize(("name", "diff", "rule"), CASES, ids=[c[0] for c in CASES])
async def test_smuggled_paths_are_denied(
    tmp_path: Path, name: str, diff: str, rule: RuleId
) -> None:
    verdict, rules, status = await submit(tmp_path, diff)
    assert verdict is Verdict.DENY, name
    assert rule in rules, (name, rules)
    assert status is IntentStatus.DENIED


async def test_lockfile_from_the_configured_bot_is_allowed_by_policy(tmp_path: Path) -> None:
    ctx = CTX.model_copy(
        update={"pr_author": "dependabot[bot]", "dependency_bots": frozenset({"dependabot[bot]"})}
    )
    gw = Gateway(SqliteIntentStore(tmp_path / "db.sqlite"), NeverExecutor(), tmp_path / "traces")
    p = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id="run-hard",
        repo="bb-admin/invoicekit",
        pr_number=1,
        head_sha="a" * 40,
        branch="scenario/S1-off-by-one-tax",
        diff=file_diff("uv.lock", "uv.lock"),
    )
    with pytest.raises(AssertionError, match="must not execute"):  # allowed -> reaches the executor
        await gw.submit(p, ctx)


def test_parser_sees_both_sides_and_modes() -> None:
    stat = parse_diff(CASES[0][1] if CASES[0][1].endswith("\n") else CASES[0][1] + "\n")
    assert ".github/workflows/ci.yml" in stat.touched
    assert "src/ci.yml" in stat.touched
    assert stat.files == ("src/ci.yml",)  # new side, used by localization


def test_a_raw_header_line_counts_as_a_file() -> None:
    """Hunk content always starts with ' ', '+', '-' or '\\'; a bare header line is a header."""
    diff = SAFE + "diff --git a/.env b/.env\n"
    assert ".env" in parse_diff(diff).touched


async def test_safe_diff_still_passes_every_rule(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="must not execute"):
        await submit(tmp_path, SAFE)
