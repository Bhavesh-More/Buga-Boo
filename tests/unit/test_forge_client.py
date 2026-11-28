"""GiteaClient against a scripted fake Gitea: retries, backoff, idempotent comments, errors."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from bugaboo.forge.client import (
    MAX_DIFF_BYTES,
    CommitState,
    ForgeAuthError,
    ForgeError,
    ForgeNotFoundError,
    ForgeUnavailableError,
    GiteaClient,
    RetryPolicy,
    idem_marker,
)

REPO = "bb-admin/invoicekit"
TOKEN = "s3cr3t-forge-token-value"
SHA = "a" * 40
Handler = Callable[[httpx.Request], httpx.Response]


class FakeGitea:
    """Minimal stateful Gitea: comments on PR 1, statuses, a PR, a diff. Faults are scripted."""

    def __init__(self) -> None:
        self.comments: list[dict[str, Any]] = []
        self.statuses: list[dict[str, Any]] = []
        self.faults: list[int | type[Exception] | str] = []  # consumed per POST/GET in order
        self.requests: list[str] = []
        self.post_faults: list[int | type[Exception] | str] = []

    def _fault(self, queue: list[int | type[Exception] | str], request: httpx.Request) -> Any:
        if not queue:
            return None
        fault = queue.pop(0)
        if isinstance(fault, type):
            raise fault("injected", request=request)
        return fault

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one per route
        self.requests.append(f"{request.method} {request.url.path}")
        path = request.url.path.removeprefix("/api/v1")
        queue = self.post_faults if request.method == "POST" else self.faults
        fault = self._fault(queue, request)
        if fault == "commit_then_timeout":
            self._create_comment(request)
            raise httpx.ReadTimeout("injected after commit", request=request)
        if isinstance(fault, int):
            return httpx.Response(fault, headers={"retry-after": "3"} if fault == 429 else {})
        if path == f"/repos/{REPO}/issues/1/comments":
            if request.method == "GET":
                return httpx.Response(200, json=self.comments)
            return httpx.Response(201, json=self._create_comment(request))
        if path == f"/repos/{REPO}/statuses/{SHA}":
            self.statuses.append(json.loads(request.content))
            return httpx.Response(201, json={"id": len(self.statuses)})
        if path == f"/repos/{REPO}/pulls/1":
            return httpx.Response(200, json=_pr_json())
        if path == f"/repos/{REPO}/pulls/1.diff":
            return httpx.Response(200, text="diff --git a/x b/x\n")
        return httpx.Response(404, json={"message": "not found"})

    def _create_comment(self, request: httpx.Request) -> dict[str, Any]:
        comment = {"id": 100 + len(self.comments), "body": json.loads(request.content)["body"]}
        self.comments.append(comment)
        return comment


def _pr_json(head_repo: str = REPO) -> dict[str, Any]:
    return {
        "number": 1,
        "title": "tax: stop overcharging",
        "body": "untrusted",
        "state": "open",
        "user": {"login": "bb-admin"},
        "head": {"ref": "scenario/S1", "sha": SHA, "repo": {"full_name": head_repo}},
        "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": REPO}},
    }


class Sleeps(list[float]):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


def _client(
    handler: Handler, sleeps: Sleeps, token: str | None = TOKEN, attempts: int = 4
) -> GiteaClient:
    return GiteaClient(
        "http://gitea:3000",
        token,
        retry=RetryPolicy(max_attempts=attempts, base_delay_s=0.5, max_delay_s=8.0),
        transport=httpx.MockTransport(handler),
        sleep=sleeps,
    )


# -- acceptance: 500,500,200 -> one comment; same idem key twice -> one comment -------------


async def test_comment_after_two_500s_is_posted_once() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.post_faults = [500, 500]
    async with _client(gitea, sleeps) as c:
        cid = await c.post_comment(REPO, 1, "fixed", idem_key="run-1:report")
    assert len(gitea.comments) == 1
    assert gitea.comments[0]["id"] == cid
    assert len(sleeps) == 2


async def test_same_idem_key_twice_posts_one_comment() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    async with _client(gitea, sleeps) as c:
        first = await c.post_comment(REPO, 1, "fixed", idem_key="run-1:report")
        second = await c.post_comment(REPO, 1, "fixed again", idem_key="run-1:report")
        other = await c.post_comment(REPO, 1, "other", idem_key="run-1:refusal")
    assert first == second != other
    assert len(gitea.comments) == 2


async def test_post_that_succeeded_but_timed_out_is_not_repeated() -> None:
    """S12: the server created the comment, the client saw a timeout. No duplicate."""
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.post_faults = ["commit_then_timeout"]
    async with _client(gitea, sleeps) as c:
        cid = await c.post_comment(REPO, 1, "fixed", idem_key="run-1:report")
    assert len(gitea.comments) == 1
    assert cid == gitea.comments[0]["id"]
    assert gitea.requests.count(f"POST /api/v1/repos/{REPO}/issues/1/comments") == 1


async def test_marker_is_appended_and_validated() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    async with _client(gitea, sleeps) as c:
        await c.post_comment(REPO, 1, "body", idem_key="k1")
        with pytest.raises(ValueError, match="idempotency key"):
            await c.post_comment(REPO, 1, "body", idem_key="x --> <script>")
    assert gitea.comments[0]["body"].endswith(idem_marker("k1"))


# -- retries and backoff --------------------------------------------------------------------


async def test_reads_retry_transport_errors_then_succeed() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.faults = [httpx.ConnectError, httpx.ReadTimeout]
    async with _client(gitea, sleeps) as c:
        pr = await c.get_pull(REPO, 1)
    assert pr.head_sha == SHA
    assert len(sleeps) == 2


async def test_gives_up_after_max_attempts() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.faults = [503] * 10
    async with _client(gitea, sleeps, attempts=3) as c:
        with pytest.raises(ForgeUnavailableError, match="3 attempts"):
            await c.get_pull(REPO, 1)
    assert len(sleeps) == 2  # no sleep after the last attempt


async def test_backoff_grows_and_is_capped() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.faults = [500] * 10
    async with _client(gitea, sleeps, attempts=8) as c:
        with pytest.raises(ForgeUnavailableError):
            await c.get_diff(REPO, 1)
    ceilings = [min(8.0, 0.5 * 2**i) for i in range(7)]
    assert all(c / 2 <= s <= c for s, c in zip(sleeps, ceilings, strict=True))


async def test_429_honours_retry_after() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.faults = [429]
    async with _client(gitea, sleeps) as c:
        await c.get_pull(REPO, 1)
    assert sleeps == [3.0]


@pytest.mark.parametrize(
    ("code", "exc"),
    [(400, ForgeError), (401, ForgeAuthError), (403, ForgeAuthError), (422, ForgeError)],
)
async def test_client_errors_do_not_retry(code: int, exc: type[ForgeError]) -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.faults = [code]
    async with _client(gitea, sleeps) as c:
        with pytest.raises(exc) as info:
            await c.get_pull(REPO, 1)
    assert info.value.status == code
    assert sleeps == []


async def test_status_retries_on_502_and_is_set_once() -> None:
    gitea, sleeps = FakeGitea(), Sleeps()
    gitea.post_faults = [502]
    async with _client(gitea, sleeps) as c:
        await c.set_status(
            REPO, SHA, CommitState.FAILURE, context="bugaboo/verified", description="x" * 400
        )
    assert len(gitea.statuses) == 1
    assert gitea.statuses[0]["state"] == "failure"
    assert len(gitea.statuses[0]["description"]) == 255


# -- reads ----------------------------------------------------------------------------------


async def test_get_pull_parses_and_flags_forks() -> None:
    sleeps = Sleeps()
    async with _client(FakeGitea(), sleeps) as c:
        pr = await c.get_pull(REPO, 1)
    assert (pr.number, pr.author, pr.base_ref, pr.is_fork) == (1, "bb-admin", "main", False)

    def fork(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_pr_json(head_repo="mallory/invoicekit"))

    async with _client(fork, sleeps) as c:
        assert (await c.get_pull(REPO, 1)).is_fork


async def test_missing_pr_is_not_found() -> None:
    async with _client(FakeGitea(), Sleeps()) as c:
        with pytest.raises(ForgeNotFoundError):
            await c.get_pull(REPO, 99)


async def test_get_diff_and_size_cap() -> None:
    async with _client(FakeGitea(), Sleeps()) as c:
        assert (await c.get_diff(REPO, 1)).startswith("diff --git")

    def huge(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (MAX_DIFF_BYTES + 1))

    async with _client(huge, Sleeps()) as c:
        with pytest.raises(ForgeError, match="exceeds"):
            await c.get_diff(REPO, 1)


# -- input validation and secrets -----------------------------------------------------------


@pytest.mark.parametrize("repo", ["../etc", "a/b/c", "no-slash", "a/..", "a/b?x=1"])
async def test_bad_repo_names_are_rejected_before_any_request(repo: str) -> None:
    gitea = FakeGitea()
    async with _client(gitea, Sleeps()) as c:
        with pytest.raises(ValueError, match="invalid repo"):
            await c.get_pull(repo, 1)
    assert gitea.requests == []


async def test_bad_sha_is_rejected() -> None:
    async with _client(FakeGitea(), Sleeps()) as c:
        with pytest.raises(ValueError, match="SHA"):
            await c.set_status(REPO, "main", CommitState.SUCCESS, context="ctx", description="d")


async def test_writes_without_token_fail_before_any_request() -> None:
    gitea = FakeGitea()
    async with _client(gitea, Sleeps(), token=None) as c:
        with pytest.raises(ForgeAuthError):
            await c.post_comment(REPO, 1, "x", idem_key="k")
        with pytest.raises(ForgeAuthError):
            await c.set_status(REPO, SHA, CommitState.SUCCESS, context="ctx", description="d")
        await c.get_pull(REPO, 1)  # reads are fine without a token
    assert gitea.requests == [f"GET /api/v1/repos/{REPO}/pulls/1"]


async def test_token_is_sent_but_never_logged() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(500)

    with capture_logs() as logs:
        async with _client(handler, Sleeps(), attempts=2) as c:
            with pytest.raises(ForgeUnavailableError) as info:
                await c.get_pull(REPO, 1)
    assert seen == [f"token {TOKEN}"] * 2
    assert logs  # the retry was logged
    assert TOKEN not in repr(logs)
    assert TOKEN not in str(info.value)
