"""Add another repository to the local Gitea and wire it the way bootstrap wires ``invoicekit``.

``pnpm run onboard -- <github-url | owner/name> [--name NAME]`` copies a public GitHub repository
into the forge's admin account (a Gitea migration, so history is kept), adds the bot as a write
collaborator, protects the default branch (only the admin may push to it), and registers the
webhook. After that, every PR opened on the repo starts a run by itself.

Idempotent: a second run changes nothing. Only public repositories: nothing here holds a GitHub
credential.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass

import httpx

from bugaboo.config import get_settings
from bugaboo.forge.bootstrap import BootstrapError, Bootstrapper, Paths, _expect
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)

HTTP_NOT_FOUND = 404
GITHUB_URL = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
SHORTHAND = re.compile(r"^([\w.-]+)/([\w.-]+)$")
NAME = re.compile(r"^[A-Za-z0-9][\w.-]{0,99}$")


@dataclass(frozen=True)
class Source:
    clone_url: str
    default_name: str


def parse_source(text: str) -> Source:
    """``https://github.com/o/r(.git)`` or ``o/r`` (GitHub shorthand) -> clone URL and name."""
    text = text.strip()
    m = GITHUB_URL.match(text) or SHORTHAND.match(text)
    if m is None:
        raise BootstrapError(f"not a GitHub URL or owner/name: {text[:80]!r}")
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    return Source(f"https://github.com/{owner}/{repo}.git", repo.lower())


def onboard(boot: Bootstrapper, source: Source, name: str) -> str:
    """Create (once) and wire the repo. Returns the default branch that was protected."""
    if not NAME.match(name):
        raise BootstrapError(f"invalid repository name: {name!r}")
    boot.repo = name
    http, owner = boot.http, boot.owner
    probe = http.get(f"/api/v1/repos/{owner}/{name}", auth=boot.admin)
    if probe.status_code == HTTP_NOT_FOUND:
        created = _expect(
            http.post(
                "/api/v1/repos/migrate",
                auth=boot.admin,
                json={
                    "clone_addr": source.clone_url,
                    "repo_name": name,
                    "repo_owner": owner,
                    "service": "git",
                    "private": False,
                    "mirror": False,
                },
            ),
            "migrate repo",
        )
        branch = str(created.json().get("default_branch") or "main")
        log.info("onboard.repo_created", repo=f"{owner}/{name}", source=source.clone_url)
    else:
        branch = str(_expect(probe, "look up repo").json().get("default_branch") or "main")
        log.info("onboard.repo_exists", repo=f"{owner}/{name}")
    boot.ensure_collaborator()
    boot.ensure_branch_protection(branch)
    boot.ensure_webhook()
    return branch


def main() -> None:
    parser = argparse.ArgumentParser(description="Add a public GitHub repo to the local Gitea.")
    parser.add_argument("source", help="https://github.com/owner/name or owner/name")
    parser.add_argument("--name", help="name in Gitea (default: the GitHub repo name, lowercased)")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    paths = Paths(secrets_dir=settings.forge_token_file.parent, seed_dir=settings.seed_dir)
    try:
        source = parse_source(args.source)
        name = args.name or source.default_name
        with httpx.Client(base_url=settings.gitea_url, timeout=300.0) as client:
            boot = Bootstrapper(settings, paths, client)
            branch = onboard(boot, source, name)
    except BootstrapError as exc:
        log.error("onboard.failed", error=str(exc))  # noqa: TRY400 - message only, no traceback
        raise SystemExit(1) from exc
    log.info(
        "onboard.done",
        repo=f"{settings.gitea_repo_owner}/{name}",
        protected=branch,
        next="open a PR on it: a run starts by itself",
    )


if __name__ == "__main__":
    main()
