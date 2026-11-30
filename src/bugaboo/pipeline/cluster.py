"""Group a large PR's failing tests by the file most likely to hold their bug.

A pull request over 400 changed lines can hide many unrelated bugs. Repairing them in one prompt
mixes their evidence, so each cluster (the failing tests that point at one suspect file) is
repaired on its own, in order, in one worktree. Pure code: frames and localization scores decide,
never a model.
"""

from __future__ import annotations

from bugaboo.pipeline.state import Cluster, Location
from bugaboo.sandbox.pytest_report import Frame


def cluster_failures(
    failing: list[str],
    frames: dict[str, list[Frame]],
    localization: list[Location],
    *,
    max_clusters: int,
    imports: dict[str, set[str]] | None = None,
) -> list[Cluster]:
    """Failing tests -> clusters, ordered by suspect rank. A test goes to the best-ranked
    localized file that appears in its stack frames, else to the best-ranked localized file its
    test file imports, else to the top suspect. Clusters past ``max_clusters`` are
    merged into the last one, so every failing test belongs to exactly one cluster."""
    if not failing or not localization:
        return []
    order = {loc.file: i for i, loc in enumerate(localization)}
    groups: dict[str, list[str]] = {}
    for test in failing:
        hit = [f.path for f in frames.get(test, []) if f.path in order]
        # An assertion failure's frames point at the test file, so fall back to what that test
        # file imports: a test of one module belongs with that module.
        hit = hit or [p for p in (imports or {}).get(test.split("::", 1)[0], set()) if p in order]
        file = min(hit, key=order.__getitem__) if hit else localization[0].file
        groups.setdefault(file, []).append(test)
    ranked = sorted(groups, key=order.__getitem__)
    if len(ranked) > max_clusters:
        merged = [t for f in ranked[max_clusters - 1 :] for t in groups[f]]
        tail_files = tuple(ranked[max_clusters - 1 :])
        out = [Cluster(tests=tuple(groups[f]), files=(f,)) for f in ranked[: max_clusters - 1]]
        return [*out, Cluster(tests=tuple(merged), files=tail_files)]
    return [Cluster(tests=tuple(groups[f]), files=(f,)) for f in ranked]
