"""Large PRs: failing tests are grouped by suspect file, each group is repaired on its own in one
worktree, a group that cannot be fixed is reported (and undone), and the comment gets one card
per bug. Also the HTML form of the comment."""

from pathlib import Path

from bugaboo.config import ReportFormat
from bugaboo.gateway.rules import Verdict
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.pipeline import repair
from bugaboo.pipeline.cluster import cluster_failures
from bugaboo.pipeline.evidence import render, render_comment
from bugaboo.pipeline.html_comment import inline, to_html
from bugaboo.pipeline.state import Cluster, Location, Outcome
from bugaboo.sandbox.pytest_report import Frame
from tests.unit.localsandbox import s1_checkout
from tests.unit.test_evidence_layout import CONTRACT, fixed_state
from tests.unit.test_repair import FAILING, FIX, ScriptedLLM, _setup, edits


def _loc(file: str) -> Location:
    return Location(file=file, function=None, start_line=1, end_line=2, score=1, reasons=())


def test_failures_are_grouped_by_the_best_ranked_file_in_their_frames() -> None:
    locs = [_loc("a.py"), _loc("b.py"), _loc("c.py")]
    frames = {
        "t1": [Frame(path="b.py", lineno=3), Frame(path="a.py", lineno=9)],
        "t2": [Frame(path="b.py", lineno=1)],
        "t3": [Frame(path="zzz.py", lineno=1)],  # not localized: goes to the top suspect
    }
    clusters = cluster_failures(["t1", "t2", "t3"], frames, locs, max_clusters=8)
    assert [(c.files, c.tests) for c in clusters] == [
        (("a.py",), ("t1", "t3")),
        (("b.py",), ("t2",)),
    ]
    assert cluster_failures([], {}, locs, max_clusters=8) == []


def test_a_test_with_no_suspect_in_its_frames_goes_with_the_module_it_imports() -> None:
    locs = [_loc("a.ts"), _loc("b.ts")]
    frames = {"x.test.ts::one": [Frame(path="x.test.ts", lineno=3)]}  # assertion in the test file
    imports = {"x.test.ts": {"b.ts"}, "y.test.ts": {"a.ts"}}
    clusters = cluster_failures(
        ["x.test.ts::one", "y.test.ts::two"], frames, locs, max_clusters=8, imports=imports
    )
    assert [(c.files, c.tests) for c in clusters] == [
        (("a.ts",), ("y.test.ts::two",)),
        (("b.ts",), ("x.test.ts::one",)),
    ]


def test_clusters_past_the_limit_are_merged_so_no_test_is_lost() -> None:
    locs = [_loc(f"f{i}.py") for i in range(5)]
    tests = [f"t{i}" for i in range(5)]
    frames = {t: [Frame(path=f"f{i}.py", lineno=1)] for i, t in enumerate(tests)}
    clusters = cluster_failures(tests, frames, locs, max_clusters=3)
    assert len(clusters) == 3
    assert sorted(t for c in clusters for t in c.tests) == tests
    assert clusters[-1].files == ("f2.py", "f3.py", "f4.py")


async def test_each_cluster_is_repaired_on_its_own_and_combined(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head), edits(head)])
    state, d = await _setup(tmp_path, llm)
    clusters = [
        Cluster(tests=(FAILING[1],), files=("invoicekit/tax.py",)),
        Cluster(tests=(FAILING[0],), files=("invoicekit/tax.py",)),
    ]
    state = state.model_copy(update={"large": True, "clusters": clusters})
    out = await repair.run(state, d, repair.RunTrace(d, state.ref.run_id))
    assert [n["status"] for n in out["bug_notes"]] == ["fixed", "fixed"]
    assert out["bug_notes"][0]["tests"] == FAILING[1]
    assert "tax.py" in out["bug_notes"][0]["diff"]
    assert len(llm.requests) == 2  # one model pass per cluster
    assert FAILING[1] in llm.requests[0].prompt
    assert FAILING[0] not in llm.requests[0].prompt.split("<untrusted")[0]
    (diff,) = out["candidate_diffs"]
    assert FIX.strip() in diff
    assert out["candidates"][0].passed


async def test_a_cluster_that_cannot_be_fixed_is_reported_and_its_edit_undone(
    tmp_path: Path,
) -> None:
    head = s1_checkout(tmp_path / "scratch")
    wrong = edits(head, text="    return 0")
    llm = ScriptedLLM([wrong, wrong])
    state, d = await _setup(tmp_path, llm)
    state = state.model_copy(
        update={
            "large": True,
            "clusters": [Cluster(tests=tuple(FAILING), files=("invoicekit/tax.py",))],
        }
    )
    out = await repair.run(state, d, repair.RunTrace(d, state.ref.run_id))
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET
    assert out["bug_notes"][0]["status"] == "unfixed"
    assert "still failing" in out["bug_notes"][0]["reason"]
    assert out["candidate_diffs"] == []  # the failed edit was undone: nothing half-changed
    assert "0 of 1 bug clusters fixed" in out["detail"]


def test_diff_for_keeps_only_the_named_files() -> None:
    diff = "diff --git a/a.py b/a.py\n+x\ndiff --git a/b.py b/b.py\n+y\n"
    assert repair.diff_for(diff, {"b.py"}) == "diff --git a/b.py b/b.py\n+y\n"


def _large_state():  # type: ignore[no-untyped-def]
    notes = [
        {
            "status": "fixed",
            "tests": "tests/test_tax.py::test_tax_rounds_half_up",
            "files": "invoicekit/tax.py",
            "root_cause": "the PR dropped the +0.5 bias",
            "approach": "restore the bias",
            "diff": "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n-a\n+b\n",
        },
        {
            "status": "unfixed",
            "tests": "tests/test_invoice.py::test_total_with_half_cent_tax",
            "files": "invoicekit/invoice.py",
            "reason": "still failing after two attempts",
        },
    ]
    return fixed_state().model_copy(update={"large": True, "bug_notes": notes})


def test_large_pr_comment_has_one_card_per_bug_with_its_reasoning() -> None:
    body = render(_large_state(), Outcome.GAVE_UP_BUDGET, "x", "0" * 64, CONTRACT)
    assert "Bugs found (2 bugs, 2 failing tests)" in body
    assert "#### Bug 1:" in body
    assert "#### Bug 2:" in body
    assert "✅ fixed and verified" in body
    assert "❌ not fixed" in body
    assert "**Why it fails:** the PR dropped the +0.5 bias" in body
    assert "**How it was fixed:** restore the bias" in body
    assert "**Why not fixed:** still failing after two attempts" in body
    assert "Diff for this bug" in body
    assert "This is a large PR" not in body or "grouped" in body  # note needs facts.lines_changed


def test_a_large_pr_says_why_it_is_high_risk() -> None:
    body = render(_large_state(), Outcome.NEEDS_APPROVAL, "x", "0" * 64, CONTRACT)
    assert "High (large PR: a maintainer approves the push)" in body


def test_html_comment_uses_html_tags_and_escapes_everything_else() -> None:
    state = _large_state().model_copy(
        update={
            "bug_notes": [
                {**_large_state().bug_notes[0], "root_cause": "<script>x</script> @admin"}
            ]
        }
    )
    html_body = render_comment(state, Outcome.FIXED_PUSHED, "x", "0" * 64, CONTRACT)
    for tag in ("<h2>", "<h3>", "<table>", "<details>", "<pre><code>", "<ul>", "<blockquote>"):
        assert tag in html_body
    assert "<script>" not in html_body
    assert "&lt;script" in html_body
    assert "```diff" not in html_body  # fences became <pre><code>
    assert "```mermaid" in html_body  # diagrams stay fences: forges draw them from fences
    assert "**" not in html_body.replace("<sub>", "")  # bold became <b>
    assert check_outgoing_text(html_body, pr_author="bb-admin").verdict is Verdict.ALLOW


def test_markdown_format_is_still_available() -> None:
    body = render_comment(
        fixed_state(), Outcome.FIXED_PUSHED, "x", "0" * 64, CONTRACT, fmt=ReportFormat.MARKDOWN
    )
    assert body.startswith("## ")
    assert "<table>" not in body


def test_inline_escapes_text_and_code_but_keeps_entities_from_defusing() -> None:
    assert (
        inline("a <b> & **bold** `x < y`") == "a &lt;b&gt; &amp; <b>bold</b> <code>x &lt; y</code>"
    )
    assert inline("&lt;script>") == "&lt;script&gt;"


def test_to_html_tables_lists_quotes_and_rules() -> None:
    md = (
        "| | |\n| --- | --- |\n| **a** | `b` |\n\n- one\n- two\n\n"
        "1. first\n2. second\n\n> quoted\n\n---\n"
    )
    out = to_html(md)
    assert "<td><b>a</b></td><td><code>b</code></td>" in out
    assert "<thead>" not in out  # an empty header row is dropped
    assert "<ul><li>one</li><li>two</li></ul>" in out
    assert "<ol><li>first</li><li>second</li></ol>" in out
    assert "<blockquote>quoted</blockquote>" in out
    assert "<hr>" in out
