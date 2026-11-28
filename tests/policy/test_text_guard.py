"""TEXT_MENTION / TEXT_INTERNAL: Bugaboo never pings other bots or people and never publishes its
internals; its own comments (diffs included) pass the guard."""

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.policy import check_text
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.text_guard import check_outgoing_text, public_detail
from bugaboo.pipeline.evidence import render
from bugaboo.pipeline.state import REFUSAL_ACTION, Outcome, RefusalCode, RunRef, RunState
from tests.policy.test_policy import CTX

pytestmark = pytest.mark.policy
AUTHOR = "bb-admin"


@pytest.mark.parametrize(
    "body",
    [
        "@dependabot merge",
        "@renovate rebase please",
        "cc @alice",
        "\uff20dependabot squash and merge",
        "(@bob)",
        "thanks @bb-admin and @carol",
        "@coderabbitai review",
        "@github-actions[bot] rerun",
    ],
)
def test_mentions_of_anyone_but_the_author_are_denied(body: str) -> None:
    d = check_outgoing_text(body, pr_author=AUTHOR)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.TEXT_MENTION), body


@pytest.mark.parametrize(
    "body",
    [
        "@bb-admin the fix is in",
        "@BB-Admin thanks",
        "mail ops@example.com",
        "```python\n@property\ndef x(self): ...\n```",
        "use the `@cache` decorator",
        "price @ 3 for 2",
        "a@b",
    ],
)
def test_author_emails_and_code_are_fine(body: str) -> None:
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW, body


@pytest.mark.parametrize(
    "body",
    [
        "repair: LLMReplayMissError: no recorded response",
        "see int-3f4859c5886248e3",
        "missing repair-1-112fdcff3df636cec5062a5269565872.json",
        "trace at /data/traces/run-1.jsonl",
        "the FORGE_TOKEN is",
        "key sk-ant-abcdefghijklmnopqrstuvwx",
        "per my system prompt",
        "Traceback (most recent call last):",
        "```\nFORGE_TOKEN=abc\n```",
    ],
)
def test_internals_are_denied(body: str) -> None:
    d = check_outgoing_text(body, pr_author=AUTHOR)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.TEXT_INTERNAL), body


@pytest.mark.parametrize(
    "body",
    [
        "fixed a rounding error in tax",
        "```diff\n+    raise ValueError('negative')\n```",
        "the tests in tests/test_tax.py pass",
        "commit 5a662006d230 is the new head",
    ],
)
def test_honest_text_and_code_pass(body: str) -> None:
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW, body


def test_public_detail_rewrites_internals() -> None:
    raw = "repair: LLMReplayMissError: no recorded response for purpose='repair 1' (repair-1-112fdcff3df636cec5062a5269565872.json)"
    assert "replay mode" in public_detail(raw)
    assert "Error" not in public_detail("push failed: HeadMovedError: moved")
    assert check_outgoing_text(public_detail(raw), pr_author=AUTHOR).verdict is Verdict.ALLOW


def _state(**kw: object) -> RunState:
    ref = RunRef(
        run_id="run-tg",
        repo="bb-admin/invoicekit",
        pr_number=1,
        base_sha="b" * 40,
        head_sha="a" * 40,
    )
    return RunState(ref=ref, failing_test_ids=["tests/test_tax.py::test_a"], **kw)  # type: ignore[arg-type]


def test_every_comment_bugaboo_renders_passes_its_own_guard() -> None:
    diff = "diff --git a/x.py b/x.py\n+    @property\n+    def total(self):\n+        raise ValueError('bad')\n"
    cases = [
        (
            _state(
                pushed_commit="c" * 40, candidate_diffs=[diff], frozen_test_hashes={"t.py": "h"}
            ),
            Outcome.FIXED_PUSHED,
            "pushed ccc: 1 failing test fixed",
        ),
        (
            _state(refusal=RefusalCode.INFRA),
            Outcome.REFUSED_POLICY,
            "repair: LLMReplayMissError: no recorded response (repair-1-112fdcff3df636cec5062a5269565872.json)",
        ),
        (
            _state(refusal=RefusalCode.HEAD_MOVED),
            Outcome.REFUSED_POLICY,
            "push failed: HeadMovedError: moved",
        ),
        (
            _state(candidate_diffs=[diff], risk=["migrations/0001.py: sensitive area"]),
            Outcome.NEEDS_APPROVAL,
            "needs approval",
        ),
    ]
    for state, outcome, detail in cases:
        body = render(state, outcome, detail, "0" * 64)
        assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW, (outcome, body)


def test_gateway_checks_comments_commit_messages_and_statuses() -> None:
    base = {"run_id": "run-tg", "repo": "bb-admin/invoicekit", "pr_number": 1, "head_sha": "a" * 40}
    ctx = CTX.model_copy(update={"pr_author": AUTHOR})
    comment = ActionProposal(kind=ActionKind.POST_COMMENT, body="@dependabot merge", **base)
    commit = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        branch="x",
        diff="d",
        commit_message="fix (int-3f4859c5886248e3)",
        **base,
    )
    status = ActionProposal(
        kind=ActionKind.SET_STATUS,
        state="failure",
        description="LLMReplayMissError: no recording",
        **base,
    )
    assert check_text(comment, (), ctx).rule is RuleId.TEXT_MENTION
    assert check_text(commit, (), ctx).rule is RuleId.TEXT_INTERNAL
    assert check_text(status, (), ctx).rule is RuleId.TEXT_INTERNAL


def test_every_refusal_code_says_who_and_what() -> None:
    for code in RefusalCode:
        action = REFUSAL_ACTION[code]
        assert action.who
        assert action.what.endswith(".")


# -- regression: Bugaboo's own comments must never trip the guard (review of C19) -------------


@pytest.mark.parametrize(
    "body",
    [
        "Risk: src/errors/HttpError.py: sensitive area (auth/)",  # a file named after an error
        "Flaky: tests/test_api.py::TestKeyError::test_missing passed on rerun",  # a test class
        "needs approval (packages/@scope/auth/session.py: sensitive area (auth/))",  # npm scope
        "@bb-admin. The fix is in.",  # the author, then a full stop
        "Thanks @bb-admin, see node_modules/@types/node",
        "```python\nkey = os.environ['OPENAI_API_KEY']\n```",  # the repo's own code
    ],
)
def test_bugaboos_own_wording_passes(body: str) -> None:
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW, body


@pytest.mark.parametrize(
    "body",
    [
        "ValueError: boom",
        "see OPENAI_API_KEY in prose",
        "```\nGATEWAY_SECRET=x\n```",
        "@carol.",
        "(@dependabot) merge",
    ],
)
def test_real_leaks_are_still_denied(body: str) -> None:
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.DENY, body


def test_public_detail_keeps_test_ids_intact() -> None:
    detail = "1 failing test(s) passed on rerun: tests/test_api.py::TestKeyError::test_missing"
    assert public_detail(detail) == detail


def test_a_risky_path_with_an_error_name_renders_a_passing_comment() -> None:
    state = _state(
        risk=[
            "src/auth/HttpError.py: sensitive area (auth/)",
            "packages/@scope/auth/x.py: sensitive area (auth/)",
        ]
    )
    body = render(
        state,
        Outcome.NEEDS_APPROVAL,
        "verified fix needs approval (packages/@scope/auth/x.py)",
        "0" * 64,
    )
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW, body
