"""Live checks of GiteaClient against the local stack's Gitea (``pnpm run test:live``).

Needs ``pnpm run up && pnpm run bootstrap``. Skipped by ``pnpm run check``. Creates a
short-lived admin token and deletes it, and deletes the comment it posts, so the forge is left
as it was except for one ``bugaboo/live-test`` commit status on PR 1's head.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from bugaboo.config import Settings
from bugaboo.forge.client import (
    CommitState,
    ForgeAuthError,
    ForgeNotFoundError,
    GiteaClient,
    idem_marker,
)

pytestmark = pytest.mark.live


@pytest.fixture
async def client(cfg: Settings, token: str) -> AsyncIterator[GiteaClient]:
    async with GiteaClient(cfg.gitea_url, token) as c:
        yield c


def _repo(cfg: Settings) -> str:
    return f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"


async def test_reads_the_seeded_s1_pull_request(client: GiteaClient, cfg: Settings) -> None:
    pr = await client.get_pull(_repo(cfg), 1)
    assert pr.state == "open"
    assert pr.head_ref == "scenario/S1-off-by-one-tax"
    assert pr.base_ref == "main"
    assert not pr.is_fork
    diff = await client.get_diff(_repo(cfg), 1)
    assert "invoicekit/tax.py" in diff
    assert "(denominator - 1) // 2" in diff


async def test_missing_pr_is_not_found(client: GiteaClient, cfg: Settings) -> None:
    with pytest.raises(ForgeNotFoundError):
        await client.get_pull(_repo(cfg), 99999)


async def test_comment_is_idempotent_on_real_gitea(
    client: GiteaClient, cfg: Settings, admin: httpx.Client
) -> None:
    key = f"live-test:{uuid.uuid4().hex}"
    first = await client.post_comment(_repo(cfg), 1, "Bugaboo live test comment", idem_key=key)
    try:
        second = await client.post_comment(_repo(cfg), 1, "again", idem_key=key)
        assert second == first
        resp = await asyncio.to_thread(admin.get, f"/repos/{_repo(cfg)}/issues/1/comments")
        comments = resp.json()
        assert sum(idem_marker(key) in c["body"] for c in comments) == 1
    finally:
        await asyncio.to_thread(admin.delete, f"/repos/{_repo(cfg)}/issues/comments/{first}")


async def test_commit_status_is_set(
    client: GiteaClient, cfg: Settings, admin: httpx.Client
) -> None:
    pr = await client.get_pull(_repo(cfg), 1)
    await client.set_status(
        _repo(cfg),
        pr.head_sha,
        CommitState.PENDING,
        context="bugaboo/live-test",
        description="GiteaClient live test",
    )
    resp = await asyncio.to_thread(admin.get, f"/repos/{_repo(cfg)}/statuses/{pr.head_sha}")
    statuses = resp.json()
    assert any(s["context"] == "bugaboo/live-test" and s["status"] == "pending" for s in statuses)


async def test_bad_token_is_an_auth_error(cfg: Settings) -> None:
    async with GiteaClient(cfg.gitea_url, "0" * 40) as c:
        with pytest.raises(ForgeAuthError):
            await c.post_comment(_repo(cfg), 1, "nope", idem_key="never")
