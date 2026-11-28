import stat
from pathlib import Path

import httpx

from bugaboo.config import load_settings
from bugaboo.forge.bootstrap import Bootstrapper, Paths, _write_secret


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
