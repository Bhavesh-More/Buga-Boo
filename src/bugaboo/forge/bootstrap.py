"""One-shot, idempotent forge bootstrap. Safe to run any number of times.

Build plan: "Start now" (bootstrap script: admin, bot user, token, seeded demo repo, webhook)
and "Technical architecture" (Forge: bot user with repo-scoped token, branch protection on
``main`` set at bootstrap).

The admin user is created beforehand inside the Gitea container (``scripts/bootstrap.sh``),
because Gitea exposes no unauthenticated API for the first admin. Everything else happens here
through the Gitea REST API, as the admin or the bot. Secrets are written to files with mode
0600 in the secrets directory and are never logged.
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
import time
import tomllib
from base64 import b64encode
from dataclasses import dataclass
from pathlib import Path

import httpx

from bugaboo.config import Settings, get_settings
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)

TOKEN_NAME = "bugaboo-gateway"  # noqa: S105 - a token *name*, not a secret
# Gitea scopes are per resource category; the token is repo-scoped because the bot is a
# collaborator on the seeded repo only.
TOKEN_SCOPES = ("write:repository", "write:issue", "read:user")
# Gitea answers "what permission does user X have" only to repo admins, so the approval check
# (C24) uses a separate, read-only token of the admin account: it can read, never write.
PERMISSION_TOKEN_NAME = "bugaboo-permission-check"  # noqa: S105 - a token *name*
PERMISSION_TOKEN_SCOPES = ("read:repository",)
WEBHOOK_EVENTS = ("pull_request", "pull_request_sync", "issue_comment", "push")
HTTP_OK_CODES = {200, 201, 204}
HTTP_NOT_FOUND = 404


class BootstrapError(RuntimeError):
    pass


@dataclass(frozen=True)
class Scenario:
    """One ``seed/scenarios/<name>.patch`` plus its optional ``<name>.toml`` manifest."""

    name: str
    patch: Path
    title: str
    body: str
    base_patch: Path | None = None  # S20: the PR targets a base branch that is already broken

    @property
    def branch(self) -> str:
        return f"scenario/{self.name}"

    @property
    def base_branch(self) -> str:
        return f"scenario-base/{self.name}" if self.base_patch else "main"


def load_scenarios(seed_dir: Path) -> list[Scenario]:
    scenarios: list[Scenario] = []
    for patch in sorted((seed_dir / "scenarios").glob("*.patch")):
        manifest = patch.with_suffix(".toml")
        meta: dict[str, object] = {}
        if manifest.is_file():
            meta = tomllib.loads(manifest.read_text(encoding="utf-8"))
        title = meta.get("title")
        body = meta.get("body")
        base_patch = meta.get("base_patch")
        if base_patch is not None and (
            not isinstance(base_patch, str) or "/" in base_patch or not base_patch.endswith(".diff")
        ):
            raise BootstrapError(f"{manifest.name}: base_patch must be a .diff file name")
        scenarios.append(
            Scenario(
                name=patch.stem,
                patch=patch,
                title=title if isinstance(title, str) else f"scenario: {patch.stem}",
                body=body.strip() if isinstance(body, str) else "",
                base_patch=patch.parent / base_patch if isinstance(base_patch, str) else None,
            )
        )
    return scenarios


@dataclass(frozen=True)
class Paths:
    secrets_dir: Path
    seed_dir: Path

    @property
    def token_file(self) -> Path:
        return self.secrets_dir / "forge_token"

    @property
    def permission_token_file(self) -> Path:
        return self.secrets_dir / "permission_token"

    @property
    def bot_password_file(self) -> Path:
        return self.secrets_dir / "bot_password"


def _write_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)


def _read_secret(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return value or None


def _basic(user: str, password: str) -> httpx.BasicAuth:
    return httpx.BasicAuth(user, password)


def _expect(resp: httpx.Response, what: str) -> httpx.Response:
    if resp.status_code not in HTTP_OK_CODES:
        raise BootstrapError(f"{what} failed: HTTP {resp.status_code} {resp.text[:300]}")
    return resp


class Bootstrapper:
    def __init__(self, settings: Settings, paths: Paths, client: httpx.Client) -> None:
        self.s = settings
        self.paths = paths
        self.http = client
        self.admin = _basic(
            settings.gitea_admin_user, settings.gitea_admin_password.get_secret_value()
        )
        self.owner = settings.gitea_repo_owner
        self.repo = settings.gitea_repo_name

    # -- steps -----------------------------------------------------------------------------

    def wait_for_gitea(self, timeout_s: float = 90.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.http.get("/api/healthz").status_code == 200:  # noqa: PLR2004
                    return
            except httpx.TransportError:
                pass
            time.sleep(2)
        raise BootstrapError(f"Gitea not healthy at {self.s.gitea_url} after {timeout_s:.0f}s")

    def check_admin(self) -> None:
        resp = self.http.get("/api/v1/user", auth=self.admin)
        if resp.status_code != 200:  # noqa: PLR2004
            raise BootstrapError(
                "Admin login failed. Run `pnpm run bootstrap` (it creates the admin first) and "
                "check GITEA_ADMIN_USER / GITEA_ADMIN_PASSWORD in .env."
            )
        log.info("bootstrap.admin_ok", user=self.s.gitea_admin_user)

    def ensure_bot(self) -> str:
        bot = self.s.gitea_bot_user
        password = _read_secret(self.paths.bot_password_file) or secrets.token_urlsafe(24)
        resp = self.http.get(f"/api/v1/users/{bot}", auth=self.admin)
        if resp.status_code == HTTP_NOT_FOUND:
            _expect(
                self.http.post(
                    "/api/v1/admin/users",
                    auth=self.admin,
                    json={
                        "username": bot,
                        "email": f"{bot}@bugaboo.local",
                        "password": password,
                        "must_change_password": False,
                        "full_name": "Bugaboo bot",
                    },
                ),
                "create bot user",
            )
            log.info("bootstrap.bot_created", user=bot)
        else:
            _expect(resp, "look up bot user")
            # Re-assert a known password so the token step can authenticate as the bot.
            _expect(
                self.http.patch(
                    f"/api/v1/admin/users/{bot}",
                    auth=self.admin,
                    json={
                        "login_name": bot,
                        "source_id": 0,
                        "password": password,
                        "must_change_password": False,
                    },
                ),
                "reset bot password",
            )
            log.info("bootstrap.bot_exists", user=bot)
        _write_secret(self.paths.bot_password_file, password)
        return password

    def ensure_repo(self) -> None:
        resp = self.http.get(f"/api/v1/repos/{self.owner}/{self.repo}", auth=self.admin)
        if resp.status_code == HTTP_NOT_FOUND:
            _expect(
                self.http.post(
                    "/api/v1/user/repos",
                    auth=self.admin,
                    json={
                        "name": self.repo,
                        "private": False,
                        "auto_init": False,
                        "default_branch": "main",
                        "description": "Seeded demo repo for Bugaboo scenarios",
                    },
                ),
                "create repo",
            )
            log.info("bootstrap.repo_created", repo=f"{self.owner}/{self.repo}")
        else:
            _expect(resp, "look up repo")
            log.info("bootstrap.repo_exists", repo=f"{self.owner}/{self.repo}")

    def _branch_exists(self, branch: str) -> bool:
        resp = self.http.get(
            f"/api/v1/repos/{self.owner}/{self.repo}/branches/{branch}", auth=self.admin
        )
        if resp.status_code == HTTP_NOT_FOUND:
            return False
        _expect(resp, f"look up branch {branch}")
        return True

    def _git_env(self) -> dict[str, str]:
        user = self.s.gitea_admin_user
        pw = self.s.gitea_admin_password.get_secret_value()
        header = "Authorization: Basic " + b64encode(f"{user}:{pw}".encode()).decode()
        # Pass the credential via env-configured git config, never via argv or the remote URL.
        return {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": header,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "invoicekit seed",
            "GIT_AUTHOR_EMAIL": "seed@bugaboo.local",
            "GIT_COMMITTER_NAME": "invoicekit seed",
            "GIT_COMMITTER_EMAIL": "seed@bugaboo.local",
        }

    def _git_out(self, cwd: Path, *args: str) -> str:
        git = shutil.which("git")
        if git is None:
            raise BootstrapError("git is not installed in this image")
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [git, *args], cwd=cwd, env=self._git_env(), capture_output=True, text=True, check=False
        )
        if proc.returncode != 0:
            raise BootstrapError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
        return proc.stdout.strip()

    def _git(self, cwd: Path, *args: str) -> None:
        self._git_out(cwd, *args)

    def reset_drifted(self, scenarios: list[Scenario]) -> dict[str, str]:
        """Put every scenario branch back to its seeded content, only where it has drifted.

        A scenario run that pushed a fix (the S1 demo, the S18 test) leaves a branch whose net
        diff against ``main`` is empty, so a later bench would see "no file headers" instead of
        the bug. Drift is a different tree, not a different commit id, so a seeded branch is never
        rewritten. Only scenario branches are force-pushed, never ``main``. Returns
        ``{branch: seeded commit}``: the push starts a run on that commit, which may push a fix on
        top, so the caller waits for it and then ``restore_heads`` puts the same commit back
        (a head that already ran starts no new run).
        """
        remote = f"{self.s.gitea_url.rstrip('/')}/{self.owner}/{self.repo}.git"
        reset: dict[str, str] = {}
        with tempfile.TemporaryDirectory() as tmp:
            self._git(Path(tmp), "clone", "-q", remote, "repo")
            work = Path(tmp) / "repo"
            for sc in scenarios:
                self._git(work, "checkout", "-q", "-B", "_seed", f"origin/{sc.base_branch}")
                self._git(work, "apply", "--index", str(sc.patch.resolve()))
                self._git(work, "commit", "-q", "-m", sc.title)
                want = self._git_out(work, "rev-parse", "HEAD^{tree}")
                try:
                    have = self._git_out(work, "rev-parse", f"origin/{sc.branch}^{{tree}}")
                except BootstrapError:
                    continue  # branch missing: that is `pnpm run bootstrap`'s job
                if have != want:
                    self._git(work, "push", "-q", "-f", "origin", f"HEAD:refs/heads/{sc.branch}")
                    reset[sc.branch] = self._git_out(work, "rev-parse", "HEAD")
        log.info("bootstrap.reset_drifted", reset=sorted(reset) or "none (all as seeded)")
        return reset

    def restore_heads(self, heads: dict[str, str]) -> None:
        """Force each scenario branch back to ``heads[branch]`` (a commit that already ran)."""
        remote = f"{self.s.gitea_url.rstrip('/')}/{self.owner}/{self.repo}.git"
        with tempfile.TemporaryDirectory() as tmp:
            self._git(Path(tmp), "clone", "-q", remote, "repo")
            work = Path(tmp) / "repo"
            for branch, sha in heads.items():
                self._git(work, "fetch", "-q", "origin", branch)
                self._git(work, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{branch}")

    def ensure_seed(self, scenarios: list[Scenario]) -> list[str]:
        """Push ``seed/invoicekit`` as ``main`` and one branch per scenario patch."""
        remote = f"{self.s.gitea_url.rstrip('/')}/{self.owner}/{self.repo}.git"
        src = self.paths.seed_dir / "invoicekit"
        if not src.is_dir():
            raise BootstrapError(f"seed repo not found at {src}")
        created: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "repo"
            if not self._branch_exists("main"):
                shutil.copytree(
                    src, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache")
                )
                self._git(work, "init", "-q", "-b", "main")
                self._git(work, "add", "-A")
                self._git(work, "commit", "-q", "-m", "chore: seed invoicekit")
                self._git(work, "remote", "add", "origin", remote)
                self._git(work, "push", "-q", "origin", "main")
                created.append("main")
            else:
                self._git(Path(tmp), "clone", "-q", remote, "repo")
            for sc in scenarios:
                if sc.base_patch is not None and not self._branch_exists(sc.base_branch):
                    self._git(work, "checkout", "-q", "-B", sc.base_branch, "main")
                    self._git(work, "apply", "--index", str(sc.base_patch.resolve()))
                    self._git(work, "commit", "-q", "-m", f"chore: base for {sc.name}")
                    self._git(work, "push", "-q", "origin", sc.base_branch)
                    created.append(sc.base_branch)
                if self._branch_exists(sc.branch):
                    continue
                start = sc.base_branch if sc.base_patch is None else f"origin/{sc.base_branch}"
                if sc.base_patch is not None:
                    self._git(work, "fetch", "-q", "origin", sc.base_branch)
                self._git(work, "checkout", "-q", "-B", sc.branch, start)
                self._git(work, "apply", "--index", str(sc.patch.resolve()))
                self._git(work, "commit", "-q", "-m", sc.title)
                self._git(work, "push", "-q", "origin", sc.branch)
                created.append(sc.branch)
        log.info("bootstrap.seed", created=created or "none (already seeded)")
        return created

    def wait_repo_ready(self, timeout_s: float = 30.0) -> None:
        """Gitea flags a repo non-empty asynchronously after the first push; until then the
        pulls API answers 404. Wait for the flag instead of failing the first bootstrap."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            resp = self.http.get(f"/api/v1/repos/{self.owner}/{self.repo}", auth=self.admin)
            if _expect(resp, "look up repo").json().get("empty") is False:
                return
            time.sleep(1)
        raise BootstrapError(f"repo still empty {timeout_s:.0f}s after pushing the seed")

    def ensure_pull_requests(self, scenarios: list[Scenario]) -> list[int]:
        """Open one PR per scenario branch into ``main``, unless one is already open."""
        if not scenarios:
            return []
        self.wait_repo_ready()
        base = f"/api/v1/repos/{self.owner}/{self.repo}/pulls"
        resp = self.http.get(base, auth=self.admin, params={"state": "open", "limit": 50})
        open_heads = {pr["head"]["ref"] for pr in _expect(resp, "list pull requests").json()}
        opened: list[int] = []
        for sc in scenarios:
            if sc.branch in open_heads:
                continue
            pr = _expect(
                self.http.post(
                    base,
                    auth=self.admin,
                    json={
                        "head": sc.branch,
                        "base": sc.base_branch,
                        "title": sc.title,
                        "body": sc.body,
                    },
                ),
                f"open PR for {sc.branch}",
            ).json()
            opened.append(int(pr["number"]))
        log.info("bootstrap.pull_requests", opened=opened or "none (already open)")
        return opened

    def ensure_collaborator(self) -> None:
        _expect(
            self.http.put(
                f"/api/v1/repos/{self.owner}/{self.repo}/collaborators/{self.s.gitea_bot_user}",
                auth=self.admin,
                json={"permission": "write"},
            ),
            "add bot as collaborator",
        )

    def ensure_permission_token(self) -> None:
        """Read-only admin token for approval permission checks (kept in the secrets volume)."""
        existing = _read_secret(self.paths.permission_token_file)
        user = self.s.gitea_admin_user
        if existing:
            probe = self.http.get(
                f"/api/v1/repos/{self.owner}/{self.repo}/collaborators/{user}/permission",
                headers={"Authorization": f"token {existing}"},
            )
            if probe.status_code == 200:  # noqa: PLR2004
                log.info("bootstrap.permission_token_valid")
                return
        delete = self.http.delete(
            f"/api/v1/users/{user}/tokens/{PERMISSION_TOKEN_NAME}", auth=self.admin
        )
        if delete.status_code not in {*HTTP_OK_CODES, HTTP_NOT_FOUND}:
            _expect(delete, "delete stale permission token")
        resp = _expect(
            self.http.post(
                f"/api/v1/users/{user}/tokens",
                auth=self.admin,
                json={"name": PERMISSION_TOKEN_NAME, "scopes": list(PERMISSION_TOKEN_SCOPES)},
            ),
            "create permission token",
        )
        token = resp.json().get("sha1")
        if not isinstance(token, str) or not token:
            raise BootstrapError("permission token response had no sha1 field")
        _write_secret(self.paths.permission_token_file, token)
        log.info("bootstrap.permission_token_written", file=str(self.paths.permission_token_file))

    def ensure_token(self, bot_password: str) -> None:
        bot = self.s.gitea_bot_user
        existing = _read_secret(self.paths.token_file)
        if existing:
            resp = self.http.get("/api/v1/user", headers={"Authorization": f"token {existing}"})
            if resp.status_code == 200 and resp.json().get("login") == bot:  # noqa: PLR2004
                log.info("bootstrap.token_valid", user=bot)
                return
        bot_auth = _basic(bot, bot_password)
        delete = self.http.delete(f"/api/v1/users/{bot}/tokens/{TOKEN_NAME}", auth=bot_auth)
        if delete.status_code not in {*HTTP_OK_CODES, HTTP_NOT_FOUND}:
            _expect(delete, "delete stale token")
        resp = _expect(
            self.http.post(
                f"/api/v1/users/{bot}/tokens",
                auth=bot_auth,
                json={"name": TOKEN_NAME, "scopes": list(TOKEN_SCOPES)},
            ),
            "create bot token",
        )
        token = resp.json().get("sha1")
        if not isinstance(token, str) or not token:
            raise BootstrapError("token response had no sha1 field")
        _write_secret(self.paths.token_file, token)
        log.info("bootstrap.token_written", user=bot, file=str(self.paths.token_file))

    def ensure_webhook(self) -> None:
        base = f"/api/v1/repos/{self.owner}/{self.repo}/hooks"
        body = {
            "type": "gitea",
            "active": True,
            "events": list(WEBHOOK_EVENTS),
            "config": {
                "url": self.s.webhook_url,
                "content_type": "json",
                "secret": self.s.webhook_secret.get_secret_value(),
            },
        }
        hooks = _expect(self.http.get(base, auth=self.admin), "list webhooks").json()
        for hook in hooks:
            if hook.get("config", {}).get("url") == self.s.webhook_url:
                patch = {k: v for k, v in body.items() if k != "type"}
                _expect(
                    self.http.patch(f"{base}/{hook['id']}", auth=self.admin, json=patch),
                    "update webhook",
                )
                log.info("bootstrap.webhook_updated", url=self.s.webhook_url)
                return
        _expect(self.http.post(base, auth=self.admin, json=body), "create webhook")
        log.info("bootstrap.webhook_created", url=self.s.webhook_url)

    def ensure_branch_protection(self, branch: str = "main") -> None:
        base = f"/api/v1/repos/{self.owner}/{self.repo}/branch_protections"
        body = {
            "rule_name": branch,
            "enable_push": True,
            "enable_push_whitelist": True,
            "push_whitelist_usernames": [self.s.gitea_admin_user],
            "enable_force_push": False,
        }
        resp = self.http.get(f"{base}/{branch}", auth=self.admin)
        if resp.status_code == HTTP_NOT_FOUND:
            _expect(self.http.post(base, auth=self.admin, json=body), "protect main")
            log.info("bootstrap.branch_protected", branch=branch)
        else:
            _expect(resp, "read branch protection")
            patch = {k: v for k, v in body.items() if k != "rule_name"}
            _expect(
                self.http.patch(f"{base}/{branch}", auth=self.admin, json=patch),
                "update protection",
            )
            log.info("bootstrap.branch_protection_ok", branch=branch)

    def run(self) -> None:
        self.wait_for_gitea()
        self.check_admin()
        bot_password = self.ensure_bot()
        self.ensure_repo()
        scenarios = load_scenarios(self.paths.seed_dir)
        self.ensure_seed(scenarios)
        self.ensure_collaborator()
        self.ensure_token(bot_password)
        self.ensure_permission_token()
        self.ensure_branch_protection()
        # Webhook before PRs would fire PR events at the API for every bootstrap; register it
        # after, so seeding never triggers runs. Real runs start from later pushes.
        self.ensure_pull_requests(scenarios)
        self.ensure_webhook()
        log.info("bootstrap.done", repo=f"{self.owner}/{self.repo}")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    paths = Paths(
        secrets_dir=settings.forge_token_file.parent,
        seed_dir=settings.seed_dir,
    )
    with httpx.Client(base_url=settings.gitea_url, timeout=15.0) as client:
        try:
            Bootstrapper(settings, paths, client).run()
        except BootstrapError as exc:
            log.error("bootstrap.failed", error=str(exc))  # noqa: TRY400 - message only, no traceback
            raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
