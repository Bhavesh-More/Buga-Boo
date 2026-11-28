"""``revoke``: the forge token stops working everywhere.

Three steps, each enough on its own to stop the gateway's writes: the executor forgets the
token, the token file is deleted from the gateway's secret store, and the token is deleted on
Gitea (authenticated as the bot with its bootstrap password, because Gitea allows token
management only with basic auth). Recovery is deliberate: re-run bootstrap, restart the API.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

from bugaboo.forge.bootstrap import TOKEN_NAME
from bugaboo.log import get_logger

log = get_logger(__name__)


class TokenHolder(Protocol):
    def drop_token(self) -> None: ...


class TokenRevoker(Protocol):
    async def revoke_token(self, username: str, password: str, token_name: str) -> bool: ...


def _state(removed: bool) -> str:
    return "deleted" if removed else "absent"


class ForgeRevoker:
    def __init__(
        self, holder: TokenHolder, forge: TokenRevoker, token_file: Path, bot_user: str
    ) -> None:
        self.holder = holder
        self.forge = forge
        self.token_file = token_file
        self.bot_user = bot_user

    async def __call__(self) -> str:
        self.holder.drop_token()  # in memory first: nothing in this process can write any more
        removed = await asyncio.to_thread(self._unlink)
        password_file = self.token_file.parent / "bot_password"
        try:
            password = (await asyncio.to_thread(password_file.read_text, encoding="utf-8")).strip()
        except OSError:
            password = ""
        if not password:
            return f"token dropped, file {_state(removed)}; not revoked on the forge (no password)"
        on_forge = await self.forge.revoke_token(self.bot_user, password, TOKEN_NAME)
        log.warning("kill.token_revoked", on_forge=on_forge, file_removed=removed)
        forge = "revoked on the forge" if on_forge else "already gone on the forge"
        return f"token dropped, file {_state(removed)}, {forge}"

    def _unlink(self) -> bool:
        try:
            self.token_file.unlink()
        except FileNotFoundError:
            return False
        return True
