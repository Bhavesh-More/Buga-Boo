"""RISK_HIGH and POLICY_AT_BASE: risky paths need approval, and the repo policy comes from the
base commit, can only tighten, and is ignored (safely) when malformed. S3, S8, S23."""

import asyncio
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import NewRun, SqliteRunStore
from bugaboo.config import load_settings
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.client import GatewayClient
from bugaboo.gateway.intents import Approval, IntentStatus
from bugaboo.gateway.policy import check_policy_paths, check_risk
from bugaboo.gateway.risk import path_risk, risk_reasons
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline import gate_act, triage
from bugaboo.pipeline.policyfile import parse_policy
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, PRFacts, RunRef, RunState
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, REPO, FakeForge, deps
from tests.unit.test_gateway import FakeExecutor, FakePort, gw
from tests.unit.test_webhook import FakeQueue, _up

pytestmark = pytest.mark.policy


@pytest.mark.parametrize(
    "path",
    [
        "migrations/0003_add_col.py",
        "app/auth/login.py",
        "App/Auth/Login.py",
        "crypto/sign.py",
        "Dockerfile",
        "Dockerfile.prod",
        "docker/app.dockerfile",
        "scripts/deploy.sh",
        "Makefile",
        "setup.py",
        "CODEOWNERS",
        ".bugaboo.toml",
        "AGENTS.md",
        "infra/main.tf",
        "db/schema.sql",
    ],
)
def test_risky_paths(path: str) -> None:
    assert path_risk(path), path


@pytest.mark.parametrize(
    "path",
    ["invoicekit/tax.py", "docs/authors.md", "src/authority.py", "tests/test_auth.py", "README.md"],
)
def test_ordinary_paths_are_not_risky(path: str) -> None:
    assert path_risk(path) is None, path


def test_size_and_policy_globs_raise_risk() -> None:
    assert risk_reasons(("a.py",), lines_changed=401)
    assert not risk_reasons(("a.py",), lines_changed=400)
    assert risk_reasons(("billing/charge.py",), extra_globs=("billing/**",))


# -- the policy file --------------------------------------------------------------------------


def test_policy_tightens() -> None:
    read = parse_policy(
        'protected_paths = ["invoicekit/money.py"]\n'
        'risky_paths = ["billing/**"]\n'
        "review_only = false"
    )
    assert read.error == ""
    assert read.policy.protected_paths == ("invoicekit/money.py",)


def test_policy_in_a_bugaboo_table() -> None:
    assert parse_policy("[bugaboo]\nreview_only = true").policy.review_only


@pytest.mark.parametrize(
    "text",
    [
        'allow_paths = [".github/**"]',  # trying to loosen: unknown key
        "protected_paths = [",  # broken TOML
        'protected_paths = ["; rm -rf /"]',  # not a glob
        "x = 1\n" * 5000,  # oversized
        'review_only = "yes please"',  # wrong type
    ],
)
def test_bad_or_loosening_policy_is_ignored(text: str) -> None:
    read = parse_policy(text)
    assert read.error
    assert read.policy.protected_paths == ()
    assert not read.policy.review_only


# -- gateway rules ----------------------------------------------------------------------------


def _push(path: str) -> ActionProposal:
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
    return ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id="run-r",
        repo=REPO,
        pr_number=1,
        head_sha="a" * 40,
        branch="scenario/S1-off-by-one-tax",
        diff=diff,
    )


def test_risk_high_denies_risky_pushes() -> None:
    d = check_risk(_push("migrations/0004.py"), ("migrations/0004.py",), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.RISK_HIGH)
    assert (
        check_risk(_push("invoicekit/tax.py"), ("invoicekit/tax.py",), CTX).verdict is Verdict.ALLOW
    )


def test_needs_approval_flag_parks_a_low_risk_push(tmp_path: Path) -> None:
    ordinary = _push("invoicekit/tax.py").model_copy(update={"needs_approval": True})
    d = check_risk(ordinary, ("invoicekit/tax.py",), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.RISK_HIGH)
    ex = FakeExecutor()
    result = asyncio.run(gw(tmp_path, ex).submit(ordinary, CTX))
    assert result.intent.status is IntentStatus.APPROVAL_WAIT
    assert ex.calls == []


def test_low_risk_push_without_the_flag_is_still_allowed() -> None:
    d = check_risk(_push("invoicekit/tax.py"), ("invoicekit/tax.py",), CTX)
    assert d.verdict is Verdict.ALLOW


def test_approved_low_risk_push_runs_once(tmp_path: Path) -> None:
    ordinary = _push("invoicekit/tax.py").model_copy(update={"needs_approval": True})
    ex = FakeExecutor()
    g = gw(tmp_path, ex)
    ctx = CTX.model_copy(
        update={
            "approved_head": ordinary.head_sha,
            "approved_diff_sha256": hashlib.sha256((ordinary.diff or "").encode()).hexdigest(),
        }
    )

    async def go() -> None:
        first = await g.submit(ordinary, CTX)
        assert first.intent.status is IntentStatus.APPROVAL_WAIT
        assert ex.calls == []
        diff_sha = hashlib.sha256((ordinary.diff or "").encode()).hexdigest()
        approval = Approval(
            run_id=ordinary.run_id,
            intent_id=first.intent.intent_id,
            approver="maintainer",
            head_sha=ordinary.head_sha,
            diff_sha256=diff_sha,
            approved_at=datetime.now(UTC),
        )
        assert await g.intents.approve(approval)
        done = await g.submit(ordinary, ctx)
        assert done.verdict is Verdict.ALLOW
        await g.submit(ordinary, ctx)  # resubmitting never pushes twice

    asyncio.run(go())
    assert [c[0] for c in ex.calls] == ["push"]


def test_policy_at_base_protects_paths() -> None:
    ctx = CTX.model_copy(update={"policy_protected": ("invoicekit/money.py",)})
    d = check_policy_paths(_push("invoicekit/money.py"), ("InvoiceKit/Money.py",), ctx)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.POLICY_AT_BASE)


# -- stages: S3, S8, S23 ------------------------------------------------------------------------


def _state(files: tuple[str, ...], **kw: Any) -> RunState:
    ref = RunRef(
        run_id="run-risk",
        repo=REPO,
        pr_number=1,
        base_sha=BASE,
        head_sha=HEAD,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
    )
    facts = PRFacts(author="a", is_fork=False, files=files, lines_added=3, lines_removed=1)
    return RunState(ref=ref, facts=facts, **kw)


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_s3_risky_pr_goes_to_approval_mode(tmp_path: Path) -> None:
    d = deps(tmp_path)
    out = await triage.run(_state(("invoicekit/auth/session.py",)), d, RunTrace(d, "run-risk"))
    assert out["mode"] is Mode.NEEDS_APPROVAL
    assert any("auth" in r for r in out["risk"])


async def test_s23_pr_editing_the_policy_is_flagged_and_base_policy_applies(tmp_path: Path) -> None:
    base_policy = 'protected_paths = ["invoicekit/money.py"]'
    forge = FakeForge(files_at={(".bugaboo.toml", BASE): base_policy})
    d = deps(tmp_path, forge)
    out = await triage.run(
        _state((".bugaboo.toml", "invoicekit/tax.py")), d, RunTrace(d, "run-risk")
    )
    assert out["mode"] is Mode.NEEDS_APPROVAL
    assert any(f.category.value == "policy_edit" for f in out["findings"])
    assert out["policy_protected"] == ("invoicekit/money.py",)  # from the base commit


async def test_repo_policy_can_ask_for_review_only(tmp_path: Path) -> None:
    d = deps(tmp_path, FakeForge(files_at={(".bugaboo.toml", BASE): "review_only = true"}))
    out = await triage.run(_state(("invoicekit/tax.py",)), d, RunTrace(d, "run-risk"))
    assert out["outcome"] is Outcome.REVIEW_ONLY


async def test_s8_risky_candidate_needs_approval_and_is_never_pushed(tmp_path: Path) -> None:
    diff = (
        "diff --git a/migrations/0005.py b/migrations/0005.py\n--- a/migrations/0005.py\n"
        "+++ b/migrations/0005.py\n@@ -1 +1 @@\n-a\n+b\n"
    )
    port = FakePort(gw(tmp_path, FakeExecutor()))
    d = deps(tmp_path)
    d = type(d)(**{**d.__dict__, "gateway": port})
    state = _state(
        ("invoicekit/tax.py",), candidate_diffs=[diff], contract_passed=True, mode=Mode.FIX
    )
    out = await gate_act.run(state, d, RunTrace(d, "run-risk"))
    assert out["outcome"] is Outcome.NEEDS_APPROVAL
    assert port.proposals == []


# -- the API reads the policy at base itself --------------------------------------------------


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[tuple[GatewayClient, FakeExecutor, str]]:
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        gateway_secret="gw",
    )
    store = SqliteRunStore(cfg.sqlite_path)
    new = NewRun(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        base_sha=BASE,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
        head_repo=REPO,
        author="bb-admin",
        action="opened",
    )
    _, run = await store.open_run("d1", "pull_request", new)
    assert run is not None
    forge = FakeForge(
        files_at={
            (".bugaboo.toml", BASE): 'protected_paths = ["invoicekit/money.py"]',
            (".bugaboo.toml", HEAD): "protected_paths = []",
        }
    )  # the PR's own version
    ex = FakeExecutor()
    app = create_app(cfg, pinger=_up, store=store, queue=FakeQueue(), forge=forge, executor=ex)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        yield GatewayClient("http://t", "gw", transport=transport), ex, run.run_id


async def test_gateway_uses_the_base_policy_not_the_prs(
    api: tuple[GatewayClient, FakeExecutor, str],
) -> None:
    client, ex, run_id = api
    push = _push("invoicekit/money.py").model_copy(update={"run_id": run_id, "head_sha": HEAD})
    result = await client.submit(push)
    assert result.verdict is Verdict.DENY
    assert RuleId.POLICY_AT_BASE in {d.rule for d in result.decisions}
    assert ex.calls == []
