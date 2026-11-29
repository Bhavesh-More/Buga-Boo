"""Typed forge client interface plus the Gitea implementation.

Build plan: "Functional specification" (Error handling: retries with backoff on forge calls,
per-step timeouts) and scenario S12 ("Forge returns 500s or times out: backoff retries;
idempotency keys prevent duplicate comments or pushes").

Retry policy:
- Reads and naturally idempotent writes (commit statuses) retry on transport errors, 429 and
  5xx, with capped exponential backoff and jitter; ``Retry-After`` is honoured (capped).
- Comments are not idempotent on the server, so each carries a hidden marker
  ``<!-- bugaboo:idem=<key> -->``. Before every POST attempt the client looks for a comment
  with that marker, so a POST that succeeded server-side but timed out client-side is never
  repeated.
- 4xx other than 429 never retry. The token is never logged.

Only ``bugaboo.gateway.Gateway`` may hold a client constructed with a token (C11).
"""

from __future__ import annotations

import asyncio
import random
import re
from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from bugaboo.config import Settings
from bugaboo.log import get_logger

log = get_logger(__name__)

REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
IDEM_RE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")
MAX_DIFF_BYTES = 2_000_000
MAX_STATUS_DESCRIPTION = 255
COMMENT_PAGE_SIZE = 50
MAX_COMMENT_PAGES = 20
HTTP_TOO_MANY = 429
HTTP_SERVER_ERROR = 500
HTTP_NOT_FOUND = 404
AUTH_FAILURES = frozenset({401, 403})

Sleep = Callable[[float], Awaitable[None]]


class ForgeError(RuntimeError):
    """A forge call failed. ``status`` is the HTTP status when there was a response."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ForgeNotFoundError(ForgeError):
    pass


class ForgeAuthError(ForgeError):
    pass


class ForgeUnavailableError(ForgeError):
    """Retries exhausted on transport errors, 429 or 5xx."""


class CommitState(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    ERROR = "error"
    FAILURE = "failure"
    WARNING = "warning"


class PullRequest(BaseModel):
    """``title`` and ``body`` are untrusted text: pass them only to the quarantined reader."""

    model_config = ConfigDict(frozen=True)

    number: int
    title: str
    body: str
    author: str
    state: str
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    head_repo: str
    base_repo: str

    @property
    def is_fork(self) -> bool:
        return self.head_repo != self.base_repo


class RetryPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)

    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Delay before retry number ``attempt`` (0-based): full jitter on 2^n, capped."""
        if retry_after is not None:
            return min(max(retry_after, 0.0), self.max_delay_s)
        ceiling: float = min(self.max_delay_s, self.base_delay_s * (2.0**attempt))
        return ceiling * (0.5 + random.random() / 2)  # noqa: S311 - jitter, not crypto


class ForgeReader(Protocol):
    async def get_pull(self, repo: str, number: int) -> PullRequest: ...

    async def list_open_pulls(self, repo: str) -> list[PullRequest]: ...

    async def list_comments(self, repo: str, number: int) -> list[tuple[str, str]]: ...

    async def get_file(self, repo: str, path: str, ref: str) -> str | None: ...

    async def get_diff(self, repo: str, number: int) -> str: ...

    async def user_can_write(self, repo: str, username: str) -> bool: ...


class ForgeWriter(Protocol):
    """Only ``bugaboo.gateway.Gateway`` holds an instance of this."""

    async def post_comment(self, repo: str, number: int, body: str, *, idem_key: str) -> int: ...

    async def set_status(
        self,
        repo: str,
        sha: str,
        state: CommitState,
        *,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None: ...

    async def revoke_token(self, username: str, password: str, token_name: str) -> bool: ...

    def drop_token(self) -> None: ...


def idem_marker(key: str) -> str:
    if not IDEM_RE.fullmatch(key):
        raise ValueError(f"invalid idempotency key: {key!r}")
    return f"<!-- bugaboo:idem={key} -->"


def _check_repo(repo: str) -> str:
    if not REPO_RE.fullmatch(repo) or ".." in repo:
        raise ValueError(f"invalid repo: {repo!r}")
    return repo


def _retry_after(resp: httpx.Response) -> float | None:
    value = resp.headers.get("retry-after", "")
    try:
        return float(value)
    except ValueError:
        return None


def _is_retryable(resp: httpx.Response) -> bool:
    return resp.status_code == HTTP_TOO_MANY or resp.status_code >= HTTP_SERVER_ERROR


def _raise_for(resp: httpx.Response, what: str) -> None:
    code = resp.status_code
    if code < 400:  # noqa: PLR2004
        return
    message = f"{what}: HTTP {code}"
    if code == HTTP_NOT_FOUND:
        raise ForgeNotFoundError(message, code)
    if code in AUTH_FAILURES:
        raise ForgeAuthError(message, code)
    raise ForgeError(message, code)


def _to_pull(data: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=data["number"],
        title=data.get("title") or "",
        body=data.get("body") or "",
        author=data["user"]["login"],
        state=data["state"],
        base_ref=data["base"]["ref"],
        base_sha=data["base"]["sha"],
        head_ref=data["head"]["ref"],
        head_sha=data["head"]["sha"],
        head_repo=data["head"]["repo"]["full_name"],
        base_repo=data["base"]["repo"]["full_name"],
    )


def token_from_settings(settings: Settings) -> str | None:
    """The gateway's token: ``FORGE_TOKEN`` if set, else the bootstrap secrets file."""
    if settings.forge_token is not None:
        return settings.forge_token.get_secret_value()
    try:
        value = settings.forge_token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


class GiteaClient:
    """httpx-based Gitea client with per-call timeouts and bounded retries."""

    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        timeout_s: float = 10.0,
        retry: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.retry = retry or RetryPolicy()
        self._sleep = sleep
        headers = {"accept": "application/json"}
        if token:
            headers["authorization"] = f"token {token}"
        self._http = httpx.AsyncClient(
            base_url=f"{self.base_url}/api/v1",
            headers=headers,
            timeout=httpx.Timeout(timeout_s),
            transport=transport,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> GiteaClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # -- transport -------------------------------------------------------------------------

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        accept: str | None = None,
        before_attempt: Callable[[], Awaitable[Any]] | None = None,
    ) -> httpx.Response | Any:
        """Send with retries. ``before_attempt`` may short-circuit by returning non-None."""
        headers = {"accept": accept} if accept else None
        last: str = ""
        for attempt in range(self.retry.max_attempts):
            if before_attempt is not None:
                found = await before_attempt()
                if found is not None:
                    return found
            retry_after: float | None = None
            try:
                resp = await self._http.request(
                    method, path, json=json, params=params, headers=headers
                )
            except httpx.TransportError as exc:
                last = type(exc).__name__
            else:
                if not _is_retryable(resp):
                    return resp
                last = f"HTTP {resp.status_code}"
                retry_after = _retry_after(resp)
            if attempt + 1 < self.retry.max_attempts:
                delay = self.retry.delay(attempt, retry_after)
                log.warning(
                    "forge.retry",
                    method=method,
                    path=path,
                    attempt=attempt + 1,
                    error=last,
                    delay_s=round(delay, 2),
                )
                await self._sleep(delay)
        raise ForgeUnavailableError(
            f"{method} {path}: gave up after {self.retry.max_attempts} attempts ({last})"
        )

    def _require_token(self) -> None:
        if not self._token:
            raise ForgeAuthError("write attempted without a forge token")

    # -- reads -----------------------------------------------------------------------------

    async def get_pull(self, repo: str, number: int) -> PullRequest:
        path = f"/repos/{_check_repo(repo)}/pulls/{int(number)}"
        resp = await self._send("GET", path)
        _raise_for(resp, f"get PR {repo}#{number}")
        return _to_pull(resp.json())

    async def list_open_pulls(self, repo: str) -> list[PullRequest]:
        """Open PRs (first 50). Used to resolve ``bb run --scenario S1`` to a PR."""
        path = f"/repos/{_check_repo(repo)}/pulls"
        resp = await self._send("GET", path, params={"state": "open", "limit": 50})
        _raise_for(resp, f"list PRs {repo}")
        return [_to_pull(item) for item in resp.json()]

    async def get_diff(self, repo: str, number: int) -> str:
        path = f"/repos/{_check_repo(repo)}/pulls/{int(number)}.diff"
        resp = await self._send("GET", path, accept="text/plain")
        _raise_for(resp, f"get diff {repo}#{number}")
        if len(resp.content) > MAX_DIFF_BYTES:
            raise ForgeError(f"diff for {repo}#{number} exceeds {MAX_DIFF_BYTES} bytes")
        return resp.text

    async def find_comment(self, repo: str, number: int, marker: str) -> int | None:
        """ID of the first comment containing ``marker``, scanning a bounded number of pages."""
        path = f"/repos/{_check_repo(repo)}/issues/{int(number)}/comments"
        for page in range(1, MAX_COMMENT_PAGES + 1):
            resp = await self._send("GET", path, params={"page": page, "limit": COMMENT_PAGE_SIZE})
            _raise_for(resp, f"list comments {repo}#{number}")
            comments = resp.json()
            for comment in comments:
                if marker in (comment.get("body") or ""):
                    return int(comment["id"])
            if len(comments) < COMMENT_PAGE_SIZE:
                return None
        return None

    async def list_comments(self, repo: str, number: int) -> list[tuple[str, str]]:
        """(author login, body) of the PR's comments, bounded. Bodies are untrusted text."""
        path = f"/repos/{_check_repo(repo)}/issues/{int(number)}/comments"
        out: list[tuple[str, str]] = []
        for page in range(1, MAX_COMMENT_PAGES + 1):
            resp = await self._send("GET", path, params={"page": page, "limit": COMMENT_PAGE_SIZE})
            _raise_for(resp, f"list comments {repo}#{number}")
            items = resp.json()
            out += [((c.get("user") or {}).get("login", ""), c.get("body") or "") for c in items]
            if len(items) < COMMENT_PAGE_SIZE:
                break
        return out

    async def get_file(self, repo: str, path: str, ref: str) -> str | None:
        """A file's text at ``ref`` (a commit SHA), or None if it does not exist there."""
        if not SHA_RE.fullmatch(ref) or ".." in path or path.startswith("/"):
            raise ValueError(f"invalid file read: {path!r} at {ref!r}")
        resp = await self._send(
            "GET",
            f"/repos/{_check_repo(repo)}/raw/{path}",
            params={"ref": ref},
            accept="text/plain",
        )
        if resp.status_code == HTTP_NOT_FOUND:
            return None
        _raise_for(resp, f"read {path} at {ref[:12]}")
        return str(resp.text)

    async def get_commit_message(self, repo: str, sha: str) -> str | None:
        """A commit's message, or None if the forge does not know the commit. Used by the
        gateway to recognise its own push after a restart (the ``Bugaboo-Run`` trailer)."""
        if not SHA_RE.fullmatch(sha):
            raise ValueError(f"invalid commit sha: {sha!r}")
        resp = await self._send("GET", f"/repos/{_check_repo(repo)}/git/commits/{sha}")
        if resp.status_code == HTTP_NOT_FOUND:
            return None
        _raise_for(resp, f"read commit {sha[:12]}")
        body = resp.json()
        message = (body.get("commit") or {}).get("message") if isinstance(body, dict) else None
        return message if isinstance(message, str) else None

    async def user_can_write(self, repo: str, username: str) -> bool:
        """Write or admin permission on ``repo``, asked of the forge (never inferred from text)."""
        if not re.fullmatch(r"[\w.-]{1,100}", username):
            return False
        resp = await self._send(
            "GET", f"/repos/{_check_repo(repo)}/collaborators/{username}/permission"
        )
        if resp.status_code in {HTTP_NOT_FOUND, 403}:
            return False
        _raise_for(resp, f"permission of {username}")
        return str(resp.json().get("permission", "")) in {"write", "admin", "owner"}

    # -- writes ----------------------------------------------------------------------------

    async def post_comment(self, repo: str, number: int, body: str, *, idem_key: str) -> int:
        """Post once per ``idem_key``: returns the existing comment's ID if already posted."""
        self._require_token()
        marker = idem_marker(idem_key)
        path = f"/repos/{_check_repo(repo)}/issues/{int(number)}/comments"

        async def already_posted() -> int | None:
            return await self.find_comment(repo, number, marker)

        result = await self._send(
            "POST", path, json={"body": f"{body}\n\n{marker}"}, before_attempt=already_posted
        )
        if isinstance(result, int):
            log.info("forge.comment_exists", repo=repo, pr=number, comment_id=result)
            return result
        _raise_for(result, f"comment on {repo}#{number}")
        comment_id = int(result.json()["id"])
        log.info("forge.comment_posted", repo=repo, pr=number, comment_id=comment_id)
        return comment_id

    async def set_status(
        self,
        repo: str,
        sha: str,
        state: CommitState,
        *,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None:
        """Commit status (latest per context wins, so retries are safe)."""
        self._require_token()
        if not SHA_RE.fullmatch(sha):
            raise ValueError(f"invalid commit SHA: {sha!r}")
        payload: dict[str, str] = {
            "state": CommitState(state).value,
            "context": context,
            "description": description[:MAX_STATUS_DESCRIPTION],
        }
        if target_url:
            payload["target_url"] = target_url
        resp = await self._send("POST", f"/repos/{_check_repo(repo)}/statuses/{sha}", json=payload)
        _raise_for(resp, f"set status {context} on {sha[:12]}")
        log.info(
            "forge.status_set", repo=repo, sha=sha[:12], context=context, state=payload["state"]
        )

    async def revoke_token(self, username: str, password: str, token_name: str) -> bool:
        """Delete the bot's API token on Gitea (basic auth: Gitea manages tokens only that way).
        True if deleted, False if it was already gone."""
        try:
            resp = await self._http.delete(
                f"/users/{username}/tokens/{token_name}",
                auth=(username, password),
                headers={"authorization": ""},
            )
        except httpx.TransportError as exc:
            raise ForgeUnavailableError(f"revoke token: {type(exc).__name__}", 0) from exc
        if resp.status_code == HTTP_NOT_FOUND:
            return False
        _raise_for(resp, "revoke token")
        return True

    def drop_token(self) -> None:
        """Forget the token: every later request is anonymous (and so cannot write)."""
        self._token = None
        self._http.headers.pop("authorization", None)
