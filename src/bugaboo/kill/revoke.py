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

from pydantic import BaseModel, ConfigDict

from bugaboo.core.credentials import CredentialStatus
from bugaboo.forge.bootstrap import TOKEN_NAME
from bugaboo.forge.client import ForgeError
from bugaboo.log import get_logger

log = get_logger(__name__)


class TokenHolder(Protocol):
    def drop_token(self) -> None: ...


class TokenRevoker(Protocol):
    async def revoke_token(self, username: str, password: str, token_name: str) -> bool: ...


class RevokeResult(BaseModel):
    """What a revocation achieved. ``status`` is REVOKED only when Gitea confirmed it; a local
    drop alone leaves REVOKE_FAILED (nothing can write from here, but the token still lives on
    the forge and someone must delete it)."""

    model_config = ConfigDict(frozen=True)

    status: CredentialStatus
    detail: str

    def __str__(self) -> str:
        return self.detail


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

    async def __call__(self) -> RevokeResult:
        self.holder.drop_token()  # in memory first: nothing in this process can write any more
        removed = await asyncio.to_thread(self._unlink)
        password_file = self.token_file.parent / "bot_password"
        try:
            password = (await asyncio.to_thread(password_file.read_text, encoding="utf-8")).strip()
        except OSError:
            password = ""
        if not password:
            return RevokeResult(
                status=CredentialStatus.REVOKE_FAILED,
                detail=f"token dropped, file {_state(removed)}; NOT revoked on the forge "
                "(no bot password to authenticate with): delete the token in Gitea by hand",
            )
        try:
            on_forge = await self.forge.revoke_token(self.bot_user, password, TOKEN_NAME)
        except ForgeError as exc:  # the token is already useless here; say what is left to do
            log.warning("kill.token_revoke_failed", error=type(exc).__name__)
            return RevokeResult(
                status=CredentialStatus.REVOKE_FAILED,
                detail=f"token dropped, file {_state(removed)}; revoking on the forge FAILED"
                f" ({type(exc).__name__}): delete it in Gitea by hand",
            )
        log.warning("kill.token_revoked", on_forge=on_forge, file_removed=removed)
        forge = "revoked on the forge" if on_forge else "already gone on the forge"
        return RevokeResult(
            status=CredentialStatus.REVOKED,
            detail=f"token dropped, file {_state(removed)}, {forge}",
        )

    def _unlink(self) -> bool:
        try:
            self.token_file.unlink()
        except FileNotFoundError:
            return False
        return True
