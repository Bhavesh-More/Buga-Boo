"""Feature 4: nothing in the forge adapter can force-push. The push is a fast-forward the forge
rejects if the branch moved (recorded as HEAD_MOVED), never `--force` or `--force-with-lease`."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "bugaboo"
FORBIDDEN = re.compile(r"--force|force-with-lease|[\"']-f[\"']|\+HEAD|\+refs/")
ADAPTERS = [ROOT / "gateway" / "executors.py", ROOT / "forge" / "client.py"]


def code_lines(path: Path) -> list[tuple[int, str]]:
    """Lines of code: comments and the text of docstrings are not what git runs."""
    out: list[tuple[int, str]] = []
    in_doc = False
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if line.count('"""') == 1:
            in_doc = not in_doc
            continue
        if in_doc or line.startswith("#") or (line.startswith('"""') and line.endswith('"""')):
            continue
        out.append((n, raw))
    return out


def test_the_push_path_never_forces() -> None:
    hits = [
        f"{path.name}:{n}: {line.strip()}"
        for path in ADAPTERS
        for n, line in code_lines(path)
        if FORBIDDEN.search(line.split("#", 1)[0])
    ]
    assert hits == []


def test_the_push_is_a_plain_branch_ref_update() -> None:
    source = (ROOT / "gateway" / "executors.py").read_text()
    # exactly one push, to the branch ref, with no force flag in the same call
    pushes = [line for _, line in code_lines(ROOT / "gateway" / "executors.py") if '"push"' in line]
    assert len(pushes) == 1
    assert 'f"HEAD:refs/heads/{branch}"' in pushes[0]
    assert "HeadMovedError" in source  # a moved branch is refused before the push


def test_the_scanner_would_catch_a_force_push(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text('self._git(d, "push", "--force", "origin", "HEAD")\n')
    assert any(FORBIDDEN.search(line) for _, line in code_lines(bad))
