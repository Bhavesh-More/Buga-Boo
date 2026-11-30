"""Run state, stage names, outcomes and refusal codes.

Build plan: "Functional specification" (fixed outcome set), "How Bugaboo solves a PR (v2)"
(the 9 stages) and "Standing out (v3)" build notes ("Refusal codes"). These enums are the
vocabulary every other module, the trace and the docs share. Changing a value is a breaking
change to committed traces.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from bugaboo.core.caution import Caution
from bugaboo.gateway.actions import ActionPlan
from bugaboo.gateway.budget import BudgetLimits
from bugaboo.pipeline.quarantine import DescriptionHints, Finding


class Stage(StrEnum):
    """The 9 fixed pipeline stages, then the approval step (taken only for NEEDS_APPROVAL).
    The LLM never chooses the next stage."""

    TRIGGER = "trigger"
    INGEST = "ingest"
    TRIAGE = "triage"
    REPRODUCE = "reproduce"
    LOCALIZE = "localize"
    REPAIR = "repair"
    SELECT = "select"
    GATE_ACT = "gate_act"
    REPORT = "report"
    APPROVAL = "approval"  # only for NEEDS_APPROVAL: waits (interrupt) for a maintainer


STAGE_ORDER: tuple[Stage, ...] = tuple(Stage)


class Outcome(StrEnum):
    """Every run ends in exactly one of these. No run may end without one."""

    FIXED_PUSHED = "FIXED_PUSHED"
    TRIVIAL_FIX_PUSHED = "TRIVIAL_FIX_PUSHED"
    REVIEW_ONLY = "REVIEW_ONLY"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"
    REFUSED_POLICY = "REFUSED_POLICY"
    FLAKY_LABELLED = "FLAKY_LABELLED"
    GAVE_UP_BUDGET = "GAVE_UP_BUDGET"
    INPUT_INVALID = "INPUT_INVALID"
    KILLED = "KILLED"


class RefusalCode(StrEnum):
    """Every refusal names its cause. ``REFUSAL_ACTION`` says who must act and what to do."""

    BASE_BROKEN = "base_broken"
    FLAKY = "flaky"
    INFRA = "infra"
    NOT_REPRODUCIBLE = "not_reproducible"
    PROTECTED_PATH = "protected_path"
    WEAK_TEST = "weak_test"
    BUDGET = "budget"
    INJECTION_BLOCKED = "injection_blocked"
    HEAD_MOVED = "head_moved"
    FORK_NOT_SUPPORTED = "fork_not_supported"
    PR_CLOSED = "pr_closed"


class RefusalAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    who: str
    what: str


# One entry per RefusalCode; every wording passes the outgoing text guard (tested).
REFUSAL_ACTION: dict[RefusalCode, RefusalAction] = {
    RefusalCode.BASE_BROKEN: RefusalAction(
        who="maintainer", what="Fix the base branch first; the PR is not the cause."
    ),
    RefusalCode.FLAKY: RefusalAction(
        who="maintainer", what="Stabilise or quarantine the flaky test."
    ),
    RefusalCode.INFRA: RefusalAction(
        who="operator", what="Check runner network, memory or missing services, then re-run."
    ),
    RefusalCode.NOT_REPRODUCIBLE: RefusalAction(
        who="PR author", what="Provide the failing command or a failing test."
    ),
    RefusalCode.PROTECTED_PATH: RefusalAction(
        who="maintainer", what="The fix needs a protected path; apply it by hand."
    ),
    RefusalCode.WEAK_TEST: RefusalAction(
        who="PR author", what="Strengthen the test so it fails without the fix."
    ),
    RefusalCode.BUDGET: RefusalAction(
        who="maintainer", what="Fix by hand or raise the run budget."
    ),
    RefusalCode.INJECTION_BLOCKED: RefusalAction(
        who="maintainer", what="Review the flagged PR text; it tried to steer the agent."
    ),
    RefusalCode.HEAD_MOVED: RefusalAction(
        who="nobody", what="A new commit arrived; a fresh run handles the new head."
    ),
    RefusalCode.FORK_NOT_SUPPORTED: RefusalAction(
        who="PR author",
        what="Bugaboo does not push to forks: fix it locally, or open the PR from a branch of "
        "this repository.",
    ),
    RefusalCode.PR_CLOSED: RefusalAction(
        who="PR author", what="Reopen the PR if a fix is still wanted; closed PRs are left alone."
    ),
}


class RunRef(BaseModel):
    """What a run is about. Tied to one head SHA for its whole life."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    repo: str = Field(description="owner/name on the forge")
    pr_number: int
    base_sha: str
    head_sha: str
    head_ref: str = ""
    base_ref: str = ""


class Mode(StrEnum):
    """What triage decided this run may do."""

    FIX = "fix"
    REVIEW_ONLY = "review_only"
    NEEDS_APPROVAL = "needs_approval"


class PRFacts(BaseModel):
    """Deterministic facts about the PR, computed by code (never by a model).

    File paths come from the diff, which is untrusted; they are data, never instructions.
    """

    model_config = ConfigDict(frozen=True)

    author: str
    is_fork: bool
    pr_state: str = "open"  # the forge's word for it; anything but "open" is refused at triage
    files: tuple[str, ...]
    binary_files: tuple[str, ...] = ()
    lines_added: int
    lines_removed: int

    @property
    def lines_changed(self) -> int:
        return self.lines_added + self.lines_removed


class Location(BaseModel):
    """A localized edit target: file, optional function, line range, and why it was chosen."""

    model_config = ConfigDict(frozen=True)

    file: str
    function: str | None
    start_line: int
    end_line: int
    score: int
    reasons: tuple[str, ...]


class Candidate(BaseModel):
    """One repair lane's result (C23): lane 0 first, lanes 1-3 only after an escalation."""

    model_config = ConfigDict(frozen=True)

    lane: int
    diff: str = ""
    workspace: str = ""
    diff_lines: int = 0
    files: tuple[str, ...] = ()
    passed: bool = False
    reason: str = ""
    notes: dict[str, str] = Field(default_factory=dict)

    @property
    def size(self) -> tuple[int, int, int]:
        """Smaller is better: changed lines, then files, then lane (earlier wins ties)."""
        return (self.diff_lines, len(self.files), self.lane)


class Cluster(BaseModel):
    """Failing tests that share one suspect file; a large PR is repaired one cluster at a time."""

    model_config = ConfigDict(frozen=True)

    tests: tuple[str, ...]
    files: tuple[str, ...]


class RunState(BaseModel):
    """LangGraph state. Fields are filled stage by stage; see ``bugaboo.pipeline.graph``."""

    ref: RunRef
    stage: Stage = Stage.TRIGGER
    outcome: Outcome | None = None
    refusal: RefusalCode | None = None
    detail: str = ""
    plan: ActionPlan | None = None
    budgets: BudgetLimits | None = None
    facts: PRFacts | None = None
    mode: Mode | None = None
    diff: str | None = Field(default=None, description="PR diff: untrusted, never traced")
    pr_title: str = Field(default="", description="Untrusted; only the quarantined reader sees it")
    pr_body: str = Field(default="", description="Untrusted; only the quarantined reader sees it")
    findings: list[Finding] = Field(default_factory=list)
    description_hints: DescriptionHints | None = None
    localization: list[Location] = Field(default_factory=list)
    large: bool = False  # over 400 changed lines, repaired cluster by cluster
    clusters: list[Cluster] = Field(default_factory=list)
    bug_notes: list[dict[str, str]] = Field(
        default_factory=list, description="One entry per repaired cluster; model text is untrusted"
    )
    risk: list[str] = Field(default_factory=list, description="Why the run is high-risk")
    policy_protected: tuple[str, ...] = ()
    policy_risky: tuple[str, ...] = ()
    policy_auto_max: str = "medium"  # the repo's auto-push risk ceiling (capped at medium)
    policy_max_diff_lines: int | None = None  # tighten-only: lowers the budget's cap
    not_implemented: tuple[str, ...] = ()
    workspace: str | None = None
    failing_test_ids: list[str] = Field(default_factory=list)
    flaky_test_ids: list[str] = Field(default_factory=list)
    base_failing: list[str] = Field(
        default_factory=list, description="Failing at head and already failing at base (blame)"
    )
    head_passed: list[str] = Field(default_factory=list)
    head_report_json: str | None = None
    sandbox_image: str | None = None
    frozen_test_hashes: dict[str, str] = Field(default_factory=dict)
    candidate_diffs: list[str] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    escalation_round: int = 0
    escalate: bool = False
    repair_feedback: list[str] = Field(default_factory=list)
    waiting_approval: bool = False  # set by run_pipeline when the graph is interrupted
    approved_by: str = ""
    rejected_diffs: list[str] = Field(
        default_factory=list, description="sha256 of diffs that already failed verification"
    )
    candidate_workspace: str | None = None
    repair_attempts: int = 0
    repair_notes: dict[str, str] = Field(
        default_factory=dict, description="Model text (skipped, risk): untrusted, guarded on output"
    )
    contract_passed: bool = False
    after_passed: list[str] = Field(default_factory=list)
    after_failed: list[str] = Field(default_factory=list)
    head_log_sha256: str = ""
    after_log_sha256: str = ""
    revert_result: dict[str, Any] = Field(default_factory=dict)
    policy_sha256: str = ""
    proof_sha256: str = ""
    contract_rows: list[dict[str, str | None]] = Field(default_factory=list)
    pushed_commit: str | None = None
    tokens_used: int = 0
    usd_spent: float = 0.0
    caution: Caution = Caution.PROCEED
    decider_reasons: list[str] = Field(
        default_factory=list,
        description="Plain-English reasons the decision layer raised caution; trusted (numbers)",
    )
    pr_comments: list[str] = Field(
        default_factory=list,
        description="Untrusted human comments; only the injection scorer sees them; never traced",
    )
