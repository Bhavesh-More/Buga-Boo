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
