"""Live checks of GiteaClient against the local stack's Gitea (``pnpm run test:live``).

Needs ``pnpm run up && pnpm run bootstrap``. Skipped by ``pnpm run check``. Creates a
short-lived admin token and deletes it, and deletes the comment it posts, so the forge is left
as it was except for one ``bugaboo/live-test`` commit status on PR 1's head.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from bugaboo.config import Settings, load_settings
from bugaboo.forge.client import (
    CommitState,
    ForgeAuthError,
    ForgeNotFoundError,
    GiteaClient,
    idem_marker,
)

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def cfg() -> Settings:
    settings = load_settings()
    try:
        httpx.get(f"{settings.gitea_url}/api/healthz", timeout=3).raise_for_status()
    except httpx.HTTPError:
        pytest.skip(f"Gitea not reachable at {settings.gitea_url}; run `pnpm run up`")
    return settings


@pytest.fixture(scope="module")
def admin(cfg: Settings) -> Iterator[httpx.Client]:
    auth = (cfg.gitea_admin_user, cfg.gitea_admin_password.get_secret_value())
    with httpx.Client(base_url=f"{cfg.gitea_url}/api/v1", auth=auth, timeout=10) as client:
        yield client


@pytest.fixture(scope="module")
def token(admin: httpx.Client, cfg: Settings) -> Iterator[str]:
    name = f"bb-live-test-{uuid.uuid4().hex[:8]}"
    resp = admin.post(
        f"/users/{cfg.gitea_admin_user}/tokens",
        json={"name": name, "scopes": ["write:repository", "write:issue", "read:user"]},
    )
    resp.raise_for_status()
    yield resp.json()["sha1"]
    admin.delete(f"/users/{cfg.gitea_admin_user}/tokens/{name}")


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
