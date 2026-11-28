"""Shared fixtures for live tests: settings, an admin client and a short-lived admin token."""

import uuid
from collections.abc import Iterator

import httpx
import pytest

from bugaboo.config import Settings, load_settings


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
