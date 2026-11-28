import stat
from pathlib import Path

import httpx

from bugaboo.config import load_settings
from bugaboo.forge.bootstrap import Bootstrapper, Paths, _write_secret, load_scenarios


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
