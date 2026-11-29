"""REVOKE against the real Gitea (``pnpm run test:live``): the token really stops working, and a
revocation Gitea does not confirm is reported as REVOKE_FAILED, never as success.

It does not touch the running stack's bot token: it creates a throwaway user, gives it a token
under the gateway's token name, revokes that with the real ``ForgeRevoker``, checks that Gitea
itself now answers 401, and deletes the user.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from bugaboo.config import Settings
from bugaboo.forge.bootstrap import TOKEN_NAME
from bugaboo.forge.client import GiteaClient
from bugaboo.gateway.intents import SqliteIntentStore
from bugaboo.kill.revoke import ForgeRevoker
from bugaboo.kill.switch import KillLevel, KillSwitch, MemoryKillStore

pytestmark = pytest.mark.live
PASSWORD = "Throwaway-Pass-1!"


class Holder:
    dropped = False

    def drop_token(self) -> None:
        self.dropped = True


@pytest.fixture
def throwaway(cfg: Settings, admin: httpx.Client) -> Iterator[tuple[str, str]]:
    """A fresh user and a token named like the gateway's: (username, token)."""
    user = f"bb-revoke-{uuid.uuid4().hex[:8]}"
    admin.post(
        "/admin/users",
        json={
            "username": user,
            "email": f"{user}@bugaboo.local",
            "password": PASSWORD,
            "must_change_password": False,
        },
    ).raise_for_status()
    made = httpx.post(
        f"{cfg.gitea_url}/api/v1/users/{user}/tokens",
        auth=(user, PASSWORD),
        json={"name": TOKEN_NAME, "scopes": ["read:user"]},
        timeout=10,
    )
    made.raise_for_status()
    yield user, made.json()["sha1"]
    admin.delete(f"/admin/users/{user}", params={"purge": "true"})


def whoami(cfg: Settings, token: str) -> int:
    return httpx.get(
        f"{cfg.gitea_url}/api/v1/user", headers={"authorization": f"token {token}"}, timeout=10
    ).status_code


def switch_with(revoker: ForgeRevoker, tmp_path: Path) -> KillSwitch:
    return KillSwitch(
        MemoryKillStore(),
        SqliteIntentStore(tmp_path / "db.sqlite"),
        tmp_path / "traces",
        revoker=revoker,
    )


async def test_revoke_deletes_the_token_on_gitea_and_reports_revoked(
    cfg: Settings, throwaway: tuple[str, str], tmp_path: Path
) -> None:
    user, token = throwaway
    assert whoami(cfg, token) == 200  # the token works before
    (tmp_path / "forge_token").write_text(token)
    (tmp_path / "bot_password").write_text(PASSWORD)
    holder = Holder()
    async with GiteaClient(cfg.gitea_url, token) as forge:
        revoker = ForgeRevoker(holder, forge, tmp_path / "forge_token", user)
        result = await switch_with(revoker, tmp_path).engage(KillLevel.REVOKE, actor="cli")
    assert result.credential.value == "REVOKED"
    assert result.revoked is True
    assert holder.dropped
    assert not (tmp_path / "forge_token").exists()
    assert whoami(cfg, token) == 401  # Gitea itself no longer accepts it


async def test_a_revocation_gitea_refuses_is_revoke_failed_and_the_token_still_works(
    cfg: Settings, throwaway: tuple[str, str], tmp_path: Path
) -> None:
    user, token = throwaway
    (tmp_path / "forge_token").write_text(token)
    (tmp_path / "bot_password").write_text("not-the-password")  # Gitea answers 401
    holder = Holder()
    async with GiteaClient(cfg.gitea_url, token) as forge:
        revoker = ForgeRevoker(holder, forge, tmp_path / "forge_token", user)
        result = await switch_with(revoker, tmp_path).engage(KillLevel.REVOKE, actor="cli")
    assert result.credential.value == "REVOKE_FAILED"
    assert result.revoked is False
    assert holder.dropped  # nothing can write from this process...
    assert whoami(cfg, token) == 200  # ...but the token still lives on Gitea: said so, in red
    assert any("FAILED" in n for n in result.notes)
