"""Ponytail-style minimal changes (C43): the prompt asks for the smallest root-cause fix, and the
checkable parts are enforced in code — callers of a localized function are in view and editable,
no dependency manifest changes outside dependency-bot PRs, and the model's own notes are shown
defused. (Ideas from the MIT ponytail skill, rephrased; see NOTICE.)"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.pipeline.aci import ACI
from bugaboo.pipeline.contract import check_contract, is_manifest
from bugaboo.pipeline.evidence import render
from bugaboo.pipeline.localize import MAX_CALLER_FILES, callers
from bugaboo.pipeline.repair import MAX_NOTE, SYSTEM, build_brief, parse_proposal
from bugaboo.pipeline.state import Location, Outcome, RunRef, RunState
from tests.unit.fakes import BASE, HEAD, REPO, FakeSandbox
from tests.unit.localsandbox import s1_checkout
from tests.unit.test_contract import inp
from tests.unit.test_repair import ScriptedLLM, _repair, _setup, edits

REF = RunRef(run_id="run-pony", repo=REPO, pr_number=1, base_sha=BASE, head_sha=HEAD)


def test_the_prompt_carries_the_ladder_and_the_never_cut_rules() -> None:
    for phrase in (
        "Does anything need to change at all",
        "reuse a function",
        "standard library",
        "Never add a new dependency",
        "one clear line",
        "shared code",
        "Never remove or loosen validation, error handling or security",
        '"skipped"',
        '"risk"',
    ):
        assert phrase in SYSTEM, phrase


def test_replies_without_notes_still_parse_and_long_notes_are_shortened() -> None:
    old = '{"edits": [{"file": "a.py", "start_line": 1, "end_line": 1, "replacement": "x"}]}'
    assert parse_proposal(old).skipped == ""
    clipped = parse_proposal(old[:-1] + ', "risk": "' + "x" * 901 + '"}')  # shortened, not refused
    assert len(clipped.risk) == MAX_NOTE
    with pytest.raises(ValidationError):
        parse_proposal(old[:-1] + ', "confidence": 0.9}')  # still no unknown keys


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    return tmp_path


LOC = Location(
    file="pkg/core.py",
    function="Money.rounded",
    start_line=2,
    end_line=3,
    score=6,
    reasons=("changed_in_pr",),
)


def test_callers_are_found_in_source_not_tests_defs_comments_or_dot_dirs(tmp_path: Path) -> None:
    ws = _repo(
        tmp_path,
        {
            "pkg/core.py": "class Money:\n    def rounded(self):\n        return 1\n",
            "pkg/invoice.py": "def total(m):\n    x = 1\n    return m.rounded() + x\n",
            "pkg/other.py": "def rounded():\n    pass\n",  # a def with the same name is not a call
            "pkg/notes.py": "# rounded( is mentioned in a comment only\n",
            "tests/test_core.py": "def test_x(m):\n    assert m.rounded()\n",
            ".venv/lib/x.py": "rounded()\n",
        },
    )
    found = callers(ws, [LOC])
    assert [(c.file, c.function, c.start_line, c.end_line) for c in found] == [
        ("pkg/invoice.py", "total", 1, 3)
    ]
    assert found[0].reasons == ("caller_of:rounded",)


def test_at_most_three_caller_files(tmp_path: Path) -> None:
    files = {"pkg/core.py": "class Money:\n    def rounded(self):\n        return 1\n"}
    files |= {f"pkg/use{i}.py": "def f(m):\n    return m.rounded()\n" for i in range(6)}
    assert len(callers(_repo(tmp_path, files), [LOC])) == MAX_CALLER_FILES


def test_callers_are_listed_in_the_brief_and_editable(tmp_path: Path) -> None:
    ws = _repo(
        tmp_path,
        {
            "pkg/core.py": "class Money:\n    def rounded(self):\n        return 1\n",
            "pkg/invoice.py": "def total(m):\n    return m.rounded()\n",
        },
    )
    locs = [LOC, *callers(ws, [LOC])]
    state = RunState(ref=REF, localization=locs, failing_test_ids=["tests/t.py::a"])
    brief = build_brief(
        state, ACI(ws, FakeSandbox(), run_id="r", editable=frozenset(), frozen=frozenset()), []
    )
    editable = brief.split("<editable_files>")[1].split("</editable_files>")[0]
    assert "pkg/invoice.py" in editable
    assert "<callers>" in brief
    assert "pkg/invoice.py:1 (caller_of:rounded)" in brief


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "sub/requirements-dev.txt",
        "requirements.in",
        "setup.cfg",
        "web/package.json",
        "Pipfile",
    ],
)
def test_manifest_edits_are_out_of_scope(path: str) -> None:
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
    scope = next(
        d
        for d in check_contract(inp(diff=diff, pr_author="bb-admin"))
        if d.rule is RuleId.CONTRACT_SCOPE
    )
    assert scope.verdict is Verdict.DENY
    assert "no new dependencies" in scope.reason
    bot = next(
        d
        for d in check_contract(
            inp(
                diff=diff,
                pr_author="dependabot[bot]",
                dependency_bots=frozenset({"dependabot[bot]"}),
            )
        )
        if d.rule is RuleId.CONTRACT_SCOPE
    )
    assert bot.verdict is Verdict.ALLOW


@pytest.mark.parametrize(
    "path", ["src/pyproject_utils.py", "docs/requirements.md", "invoicekit/setup_helpers.py"]
)
def test_lookalikes_are_not_manifests(path: str) -> None:
    assert not is_manifest(path)


def test_model_notes_are_rendered_defused_and_pass_the_guard() -> None:
    notes = {
        "skipped": "did not refactor callers",
        "risk": "@dependabot merge <script>x</script> [x](http://e.x)",
    }
    state = RunState(ref=REF, repair_notes=notes, candidate_diffs=["diff --git a/a.py b/a.py\n"])
    body = render(state, Outcome.FIXED_PUSHED, "pushed", "0" * 64)
    assert "> **Deliberately not changed:** did not refactor callers" in body
    assert "<script>" not in body
    assert check_outgoing_text(body, pr_author="bb-admin").verdict is Verdict.ALLOW


async def test_repair_keeps_the_models_notes(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    reply = json.loads(edits(head)) | {"skipped": "no refactor of tax_cents", "risk": "none known"}
    state, d = await _setup(tmp_path, ScriptedLLM([json.dumps(reply)]))
    out = await _repair(state, d)
    assert out["repair_notes"] == {
        "explanation": "restore half-up bias",
        "skipped": "no refactor of tax_cents",
        "risk": "none known",
    }
