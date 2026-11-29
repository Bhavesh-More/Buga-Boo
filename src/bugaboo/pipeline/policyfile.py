"""The repository's own policy, ``.bugaboo.toml``, read at the PR's **base** commit.

Build plan: "Policy from the base branch" build note ("A PR that edits them doesn't change the
rules for its own run, and the edit raises risk to high") and S23; feature 7 of the must-have
list for the schema. Tighten-only: a repository can protect more paths, mark more paths risky,
ask for review-only, lower the diff-size cap or lower the auto-push risk ceiling, but can never
relax a built-in rule (the P-rules in SAFETY.md). Anything malformed is ignored (built-ins still
apply) and reported.

Two spellings are accepted and may be mixed: the flat keys this project started with
(``protected_paths``, ``risky_paths``, ``review_only``) and the spec's tables::

    [tests]    command, paths, fixture_paths
    [policy]   auto_push_max_risk, max_diff_lines, protected_paths, generated_paths,
               risky_paths, review_only, require_regression_test
    [models]   strong, cheap                     (tier names; only "default" exists)

Every table forbids unknown keys, so a typo is an invalid file, not a silently missing rule.
``[tests]``, ``require_regression_test`` and ``[models]`` are validated and recorded but not yet
acted on (reproduce runs pytest; the regression-test requirement is a later feature).
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

POLICY_PATH = ".bugaboo.toml"
MAX_POLICY_BYTES = 16_000
_GLOB = r"^[\w.*?/\[\]-]{1,200}$"
RiskName = Literal["low", "medium", "high"]
AUTO_PUSH_CEILING = "medium"  # P-006: no file can raise it above this
_ORDER = {"low": 0, "medium": 1, "high": 2}
MAX_DIFF_LINES_LIMIT = 10_000
Globs = tuple[str, ...]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TestsSection(_Strict):
    __test__ = False  # not a pytest class

    command: tuple[str, ...] = Field(default=("python", "-m", "pytest", "-q"), max_length=20)
    paths: Globs = Field(default=(), max_length=100)
    fixture_paths: Globs = Field(default=(), max_length=100)


class PolicySection(_Strict):
    auto_push_max_risk: RiskName = "medium"
    max_diff_lines: int | None = Field(default=None, gt=0, le=MAX_DIFF_LINES_LIMIT)
    protected_paths: Globs = Field(default=(), max_length=100)
    generated_paths: Globs = Field(default=(), max_length=100)
    risky_paths: Globs = Field(default=(), max_length=100)
    review_only: bool = False
    require_regression_test: bool = False


class ModelsSection(_Strict):
    strong: Literal["default"] = "default"
    cheap: Literal["default"] = "default"


class RawPolicy(_Strict):
    """The file as written: flat keys and tables, validated strictly."""

    tests: TestsSection = TestsSection()
    policy: PolicySection = PolicySection()
    models: ModelsSection = ModelsSection()
    protected_paths: Globs = Field(default=(), max_length=100)
    risky_paths: Globs = Field(default=(), max_length=100)
    review_only: bool = False


class RepoPolicy(BaseModel):
    """What the rest of the code reads: the file merged into effective, tighten-only values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protected_paths: Globs = Field(default=(), max_length=300)  # protected + generated (P-005)
    risky_paths: Globs = Field(default=(), max_length=200)
    review_only: bool = False
    auto_push_max_risk: RiskName = "medium"  # already capped (P-006)
    max_diff_lines: int | None = None  # None: no repo cap; the budget's value applies
    require_regression_test: bool = False
    test_paths: Globs = ()
    fixture_paths: Globs = ()

    def diff_line_cap(self, budget: int) -> int:
        """Tighten-only: the repository can lower the budget's cap, never raise it."""
        return budget if self.max_diff_lines is None else min(budget, self.max_diff_lines)


class PolicyRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    policy: RepoPolicy = RepoPolicy()
    found: bool = False
    error: str = ""
    sha256: str = ""  # of the file as read at base ("" when there is none): in the proof bundle


class FileReader(Protocol):
    async def get_file(self, repo: str, path: str, ref: str) -> str | None: ...


def cap_risk(name: str) -> RiskName:
    """P-006: whatever the file says, auto-push is never allowed above medium risk."""
    return "medium" if _ORDER[name] > _ORDER[AUTO_PUSH_CEILING] else name  # type: ignore[return-value]


def _merge(raw: RawPolicy) -> RepoPolicy:
    p = raw.policy
    return RepoPolicy(
        protected_paths=tuple(
            dict.fromkeys((*raw.protected_paths, *p.protected_paths, *p.generated_paths))
        ),
        risky_paths=tuple(dict.fromkeys((*raw.risky_paths, *p.risky_paths))),
        review_only=raw.review_only or p.review_only,
        auto_push_max_risk=cap_risk(p.auto_push_max_risk),
        max_diff_lines=p.max_diff_lines,
        require_regression_test=p.require_regression_test,
        test_paths=raw.tests.paths,
        fixture_paths=raw.tests.fixture_paths,
    )


def _all_globs(raw: RawPolicy) -> Globs:
    p, t = raw.policy, raw.tests
    return (
        *raw.protected_paths,
        *raw.risky_paths,
        *p.protected_paths,
        *p.generated_paths,
        *p.risky_paths,
        *t.paths,
        *t.fixture_paths,
    )


def parse_policy(text: str) -> PolicyRead:
    if len(text.encode()) > MAX_POLICY_BYTES:
        return PolicyRead(found=True, error="policy file too large; ignored")
    try:
        data = tomllib.loads(text)
        raw = RawPolicy.model_validate(data.get("bugaboo", data))
    except (tomllib.TOMLDecodeError, ValidationError, AttributeError) as exc:
        return PolicyRead(found=True, error=f"invalid policy ignored ({type(exc).__name__})")
    if any(not re.match(_GLOB, g) for g in _all_globs(raw)):
        return PolicyRead(found=True, error="invalid glob in policy; ignored")
    return PolicyRead(policy=_merge(raw), found=True)


async def read_policy_at_base(forge: FileReader, repo: str, base_sha: str) -> PolicyRead:
    """``.bugaboo.toml`` as it is on the base commit (never the PR's version)."""
    text = await forge.get_file(repo, POLICY_PATH, base_sha)
    if text is None:
        return PolicyRead()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return parse_policy(text).model_copy(update={"sha256": digest})
