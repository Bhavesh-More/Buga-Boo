from pathlib import Path

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.config import load_settings


async def _up() -> bool:
    return True


async def _down() -> bool:
    return False


@pytest.mark.parametrize(("pinger", "code", "state"), [(_up, 200, "ok"), (_down, 503, "degraded")])
async def test_healthz(
    pinger: object, code: int, state: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    app = create_app(load_settings(bb_mode="replay"), pinger=pinger)  # type: ignore[arg-type]
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            resp = await client.get("/healthz")
    assert resp.status_code == code
    body = resp.json()
    assert body["status"] == state
    assert body["mode"] == "replay"
