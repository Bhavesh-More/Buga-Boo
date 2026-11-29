import json
import stat
from pathlib import Path

import httpx
import pytest

from bugaboo.config import load_settings
from bugaboo.forge.bootstrap import (
    BootstrapError,
    Bootstrapper,
    Paths,
    _write_secret,
    load_scenarios,
)


def test_secret_files_are_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "secrets" / "forge_token"
    _write_secret(target, "abc")
    assert target.read_text() == "abc"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_valid_token_is_kept(tmp_path: Path) -> None:
    """Second bootstrap run must not mint a new token when the stored one still works."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json={"login": "bugaboo-bot"})
        return httpx.Response(500)

    paths = Paths(secrets_dir=tmp_path, seed_dir=tmp_path)
    _write_secret(paths.token_file, "existing-token")
    settings = load_settings(bb_mode="replay")
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gitea") as client:
        Bootstrapper(settings, paths, client).ensure_token("pw")
    assert calls == ["GET /api/v1/user"]
    assert paths.token_file.read_text() == "existing-token"


def test_scenarios_load_title_and_body_from_manifest() -> None:
    seed = Path(__file__).resolve().parents[2] / "seed"
    s1 = next(s for s in load_scenarios(seed) if s.name.startswith("S1-"))
    assert s1.branch == "scenario/S1-off-by-one-tax"
    assert s1.title.startswith("tax:")
    assert "cent" in s1.body
    assert "expected" not in s1.body


def test_pull_requests_open_once(tmp_path: Path) -> None:
    patch = tmp_path / "scenarios" / "S9-x.patch"
    patch.parent.mkdir()
    patch.write_text("")
    open_heads: list[str] = []
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/invoicekit"):
            return httpx.Response(200, json={"empty": False})
        if request.method == "GET":
            return httpx.Response(200, json=[{"head": {"ref": h}} for h in open_heads])
        posts.append(request.content.decode())
        open_heads.append("scenario/S9-x")
        return httpx.Response(201, json={"number": 7})

    paths = Paths(secrets_dir=tmp_path, seed_dir=tmp_path)
    scenarios = load_scenarios(tmp_path)
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gitea") as client:
        b = Bootstrapper(load_settings(bb_mode="replay"), paths, client)
        assert b.ensure_pull_requests(scenarios) == [7]
        assert b.ensure_pull_requests(scenarios) == []
    assert len(posts) == 1
    assert '"base":"main"' in posts[0].replace(" ", "")


def test_s20_targets_its_own_broken_base_branch() -> None:
    seed = Path(__file__).resolve().parents[2] / "seed"
    s20 = next(s for s in load_scenarios(seed) if s.name.startswith("S20-"))
    assert s20.base_patch is not None
    assert s20.base_patch.is_file()
    assert s20.base_branch == "scenario-base/S20-base-already-broken"
    s1 = next(s for s in load_scenarios(seed) if s.name.startswith("S1-"))
    assert s1.base_branch == "main"


@pytest.mark.parametrize("bad", ['"../evil.diff"', '"x.patch"', "3"])
def test_base_patch_must_be_a_local_diff(tmp_path: Path, bad: str) -> None:
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "S99-x.patch").write_text("")
    (tmp_path / "scenarios" / "S99-x.toml").write_text(f"base_patch = {bad}\n")
    with pytest.raises(BootstrapError):
        load_scenarios(tmp_path)


def test_pull_request_for_a_based_scenario_targets_that_base(tmp_path: Path) -> None:
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "scenarios" / "S20-x.patch").write_text("")
    (tmp_path / "scenarios" / "S20-b.diff").write_text("")
    (tmp_path / "scenarios" / "S20-x.toml").write_text('base_patch = "S20-b.diff"\n')
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/invoicekit"):
            return httpx.Response(200, json={"empty": False})
        if request.method == "GET":
            return httpx.Response(200, json=[])
        posts.append(request.content.decode())
        return httpx.Response(201, json={"number": 9})

    paths = Paths(secrets_dir=tmp_path, seed_dir=tmp_path)
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gitea") as client:
        Bootstrapper(load_settings(bb_mode="replay"), paths, client).ensure_pull_requests(
            load_scenarios(tmp_path)
        )
    assert '"base":"scenario-base/S20-x"' in posts[0].replace(" ", "")


def test_permission_token_is_read_only_kept_when_valid_and_owner_only(tmp_path: Path) -> None:
    """C24: Gitea shows other users' permissions only to admins, so the approval check gets its
    own read-only admin token; a valid one is kept, a stale one replaced."""
    calls: list[str] = []
    valid = {"ok": False}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/permission"):
            return httpx.Response(200 if valid["ok"] else 401, json={"permission": "owner"})
        if request.method == "DELETE":
            return httpx.Response(404)
        body = json.loads(request.content)
        assert body["scopes"] == ["read:repository"]  # read only: it can never write
        return httpx.Response(201, json={"sha1": "p" * 40})

    paths = Paths(secrets_dir=tmp_path, seed_dir=tmp_path)
    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gitea") as client:
        b = Bootstrapper(load_settings(bb_mode="replay"), paths, client)
        b.ensure_permission_token()  # none yet: created
        assert paths.permission_token_file.read_text() == "p" * 40
        assert stat.S_IMODE(paths.permission_token_file.stat().st_mode) == 0o600
        valid["ok"] = True
        calls.clear()
        b.ensure_permission_token()  # valid: kept, nothing created
        assert not any(c.startswith("POST") for c in calls)


def _git(cwd: Path, *args: str) -> str:
    import subprocess  # noqa: PLC0415

    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(cwd),
    }
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_reset_drifted_restores_only_branches_whose_content_changed(tmp_path: Path) -> None:
    """A fix pushed onto a scenario branch (the S1 demo) leaves an empty net diff; the bench must
    put the seeded bug back, and must not rewrite a branch that still matches the seed."""
    seed = tmp_path / "seed"
    (seed / "scenarios").mkdir(parents=True)
    (seed / "invoicekit").mkdir()
    (seed / "invoicekit" / "a.py").write_text("x = 1\n")
    for sid in ("S1-a", "S2-b"):
        (seed / "scenarios" / f"{sid}.patch").write_text(
            "diff --git a/invoicekit/a.py b/invoicekit/a.py\n--- a/invoicekit/a.py\n"
            f"+++ b/invoicekit/a.py\n@@ -1 +1 @@\n-x = 1\n+x = {len(sid)}\n"
        )
    remote = tmp_path / "gitea" / "bb-admin" / "invoicekit.git"
    remote.parent.mkdir(parents=True)
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    scenarios = load_scenarios(seed)
    seed_repo = tmp_path / "seed_repo"
    seed_repo.mkdir()
    _git(seed_repo, "init", "-q", "-b", "main")
    (seed_repo / "a.py").write_text("x = 1\n")
    (seed_repo / "invoicekit").mkdir()
    (seed_repo / "invoicekit" / "a.py").write_text("x = 1\n")
    _git(seed_repo, "add", "-A")
    _git(seed_repo, "commit", "-q", "-m", "seed")
    _git(seed_repo, "remote", "add", "origin", str(remote))
    _git(seed_repo, "push", "-q", "origin", "main")
    for sc in scenarios:
        _git(seed_repo, "checkout", "-q", "-B", sc.branch, "main")
        _git(seed_repo, "apply", "--index", str(sc.patch.resolve()))
        _git(seed_repo, "commit", "-q", "-m", sc.title)
        _git(seed_repo, "push", "-q", "origin", sc.branch)
    s1 = scenarios[0].branch
    s2 = scenarios[1].branch
    before_s2 = _git(remote, "rev-parse", s2)
    # the demo "fixes" S1: the branch's content is main's again
    _git(seed_repo, "checkout", "-q", s1)
    _git(seed_repo, "reset", "-q", "--hard", "main")
    _git(seed_repo, "commit", "-q", "--allow-empty", "-m", "fix")
    _git(seed_repo, "push", "-q", "-f", "origin", s1)
    drifted_head = _git(remote, "rev-parse", s1)

    settings = load_settings(bb_mode="replay", gitea_url=f"file://{tmp_path / 'gitea'}")
    paths = Paths(secrets_dir=tmp_path, seed_dir=seed)
    with httpx.Client(base_url="http://unused") as client:
        b = Bootstrapper(settings, paths, client)
        moved = b.reset_drifted(scenarios)
        assert list(moved) == [s1]
        assert b.reset_drifted(scenarios) == {}  # idempotent
    assert _git(remote, "rev-parse", s1) != drifted_head
    assert _git(remote, "rev-parse", s1) == moved[s1]
    assert _git(remote, "rev-parse", f"{s1}^{{tree}}") != _git(remote, "rev-parse", "main^{tree}")
    assert _git(remote, "rev-parse", s2) == before_s2  # an untouched branch is not rewritten
