"""The repository's own policy, ``.bugaboo.toml``, read at the PR's **base** commit.

Build plan: "Policy from the base branch" build note ("A PR that edits them doesn't change the
rules for its own run, and the edit raises risk to high") and S23. Tighten-only: a repository
can protect more paths, mark more paths risky, or ask for review-only, but can never relax a
built-in rule. Anything malformed is ignored (built-ins still apply) and reported.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

POLICY_PATH = ".bugaboo.toml"
MAX_POLICY_BYTES = 16_000
_GLOB = r"^[\w.*?/\[\]-]{1,200}$"


class RepoPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    protected_paths: tuple[str, ...] = Field(default=(), max_length=100)
    risky_paths: tuple[str, ...] = Field(default=(), max_length=100)
    review_only: bool = False


class PolicyRead(BaseModel):
    model_config = ConfigDict(frozen=True)

    policy: RepoPolicy = RepoPolicy()
    found: bool = False
    error: str = ""
    sha256: str = ""  # of the file as read at base ("" when there is none): in the proof bundle


class FileReader(Protocol):
    async def get_file(self, repo: str, path: str, ref: str) -> str | None: ...


def parse_policy(text: str) -> PolicyRead:
    if len(text.encode()) > MAX_POLICY_BYTES:
        return PolicyRead(found=True, error="policy file too large; ignored")
    try:
        raw = tomllib.loads(text)
        policy = RepoPolicy.model_validate(raw.get("bugaboo", raw))
    except (tomllib.TOMLDecodeError, ValidationError, AttributeError) as exc:
        return PolicyRead(found=True, error=f"invalid policy ignored ({type(exc).__name__})")
    bad = [g for g in (*policy.protected_paths, *policy.risky_paths) if not re.match(_GLOB, g)]
    if bad:
        return PolicyRead(found=True, error="invalid glob in policy; ignored")
    return PolicyRead(policy=policy, found=True)


async def read_policy_at_base(forge: FileReader, repo: str, base_sha: str) -> PolicyRead:
    """``.bugaboo.toml`` as it is on the base commit (never the PR's version)."""
    text = await forge.get_file(repo, POLICY_PATH, base_sha)
    if text is None:
        return PolicyRead()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return parse_policy(text).model_copy(update={"sha256": digest})
