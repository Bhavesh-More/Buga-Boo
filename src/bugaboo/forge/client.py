"""Typed forge client interface plus the Gitea implementation.

Build plan: "Functional specification" (error handling: retries with backoff, per-step timeouts)
and scenario S12 (idempotency keys prevent duplicate writes).
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict


class PullRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    title: str
    body: str
    author: str
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    head_repo: str
    base_repo: str


class ForgeReader(Protocol):
    async def get_pull(self, repo: str, number: int) -> PullRequest: ...

    async def get_diff(self, repo: str, number: int) -> str: ...

    async def user_can_write(self, repo: str, username: str) -> bool: ...


class ForgeWriter(Protocol):
    """Only ``bugaboo.gateway.Gateway`` holds an instance of this."""

    async def post_comment(self, repo: str, number: int, body: str, *, idem_key: str) -> int: ...

    async def set_status(
        self, repo: str, sha: str, state: str, context: str, description: str
    ) -> None: ...

    async def revoke_token(self) -> None: ...


class GiteaClient:
    """httpx-based Gitea client with timeouts and bounded retries."""

    def __init__(self, base_url: str, token: str | None) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token

    async def get_pull(self, repo: str, number: int) -> PullRequest:
        raise NotImplementedError("TODO(C04)")

    async def get_diff(self, repo: str, number: int) -> str:
        raise NotImplementedError("TODO(C04)")

    async def user_can_write(self, repo: str, username: str) -> bool:
        raise NotImplementedError("TODO(C24)")

    async def post_comment(self, repo: str, number: int, body: str, *, idem_key: str) -> int:
        raise NotImplementedError("TODO(C04)")

    async def set_status(
        self, repo: str, sha: str, state: str, context: str, description: str
    ) -> None:
        raise NotImplementedError("TODO(C04)")

    async def revoke_token(self) -> None:
        raise NotImplementedError("TODO(C20)")
