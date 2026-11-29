"""Risk level, computed in code from paths and size (never from PR text or a model).

Build plan: "Standing out (v3)" build notes ("Risk level": `.github/**`, lockfiles, Dockerfiles,
shell or build scripts, `auth/**`, `crypto/**`, policy files, or more than 400 lines force
approval) and "Policy from the base branch". CI, lockfile and secret paths are denied outright
by their own rules; this module covers paths a fix may touch only with a maintainer's approval.
"""

from __future__ import annotations

from enum import IntEnum
from fnmatch import fnmatch
from pathlib import PurePosixPath

POLICY_FILES = frozenset({".bugaboo.toml", "agents.md", "codeowners", ".gitattributes"})
RISKY_DIRS = frozenset(
    {
        "migrations",
        "migration",
        "alembic",
        "auth",
        "authentication",
        "crypto",
        "security",
        "permissions",
        "deploy",
        "infra",
        "terraform",
        "helm",
    }
)
RISKY_NAMES = frozenset({"makefile", "setup.py", "noxfile.py", "manage.py", "procfile"})
RISKY_SUFFIXES = (".sh", ".bash", ".ps1", ".bat", ".tf", ".sql")
LARGE_PR_LINES = 400
MEDIUM_LINES = 50  # above this (and below the high rules) a change is medium risk


class Level(IntEnum):
    """Risk, ordered. HIGH always needs a maintainer; MEDIUM only if the repo's policy asks."""

    LOW = 0
    MEDIUM = 1
    HIGH = 2

    @property
    def label(self) -> str:
        return self.name.lower()


def is_policy_file(path: str) -> bool:
    return PurePosixPath(path.lower()).name in POLICY_FILES


def _dir_risk(parts: tuple[str, ...]) -> str | None:
    hit = next((p for p in parts[:-1] if p in RISKY_DIRS), None)
    return f"sensitive area ({hit}/)" if hit else None


def _name_risk(name: str) -> str | None:
    if name in POLICY_FILES:
        return "policy file"
    if name.startswith("dockerfile") or name.endswith(
        (".dockerfile", "docker-compose.yml", "compose.yaml")
    ):
        return "container build"
    if name in RISKY_NAMES or name.endswith(RISKY_SUFFIXES):
        return "script or build file"
    return None


def path_risk(path: str, extra_globs: tuple[str, ...] = ()) -> str | None:
    """Why a path is high-risk, or None. Case-insensitive."""
    lower = path.lower()
    parts = PurePosixPath(lower).parts
    if not parts:
        return None
    why = _name_risk(parts[-1]) or _dir_risk(parts)
    if why is None:
        why = next(
            (f"risky by repo policy ({g})" for g in extra_globs if fnmatch(lower, g.lower())), None
        )
    return f"{path}: {why}" if why else None


def protected_risk(path: str, protected: tuple[str, ...]) -> str | None:
    """R-005: a path the repository's policy protects."""
    lower = path.lower()
    hit = next((g for g in protected if fnmatch(lower, g.lower())), None)
    return f"{path}: protected by repo policy ({hit})" if hit else None


def risk_reasons(
    paths: tuple[str, ...],
    lines_changed: int = 0,
    extra_globs: tuple[str, ...] = (),
    protected: tuple[str, ...] = (),
) -> list[str]:
    reasons = [r for p in paths if (r := path_risk(p, extra_globs))]
    reasons += [r for p in paths if (r := protected_risk(p, protected))]
    if lines_changed > LARGE_PR_LINES:
        reasons.append(f"{lines_changed} changed lines > {LARGE_PR_LINES}")
    return list(dict.fromkeys(reasons))


def risk_level(
    paths: tuple[str, ...],
    lines_changed: int = 0,
    extra_globs: tuple[str, ...] = (),
    protected: tuple[str, ...] = (),
) -> tuple[Level, list[str]]:
    """Computed from facts only (never a model's opinion): any high reason makes it HIGH; else
    more than ``MEDIUM_LINES`` changed lines makes it MEDIUM; else LOW."""
    reasons = risk_reasons(paths, lines_changed, extra_globs, protected)
    if reasons:
        return Level.HIGH, reasons
    if lines_changed > MEDIUM_LINES:
        return Level.MEDIUM, [f"{lines_changed} changed lines > {MEDIUM_LINES}"]
    return Level.LOW, []
