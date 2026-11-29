"""`/bugaboo approve <run-id>`: a maintainer approves a NEEDS_APPROVAL run (C24, S8).

Build plan: Approval row ("needs a `/patchwarden approve <run-id>` comment from a user whose
forge permission is checked through the API, not inferred from text. No approval within the
timeout means no action"), "Commit-tied intents" (an approval is for one head) and the kill
switch (a stopped run cannot be approved).

The command is the whole first line of a new comment. Identity is the webhook's
``sender.login`` (the forge's word, not the comment text), never the bot. Every refusal is
traced into the run (``approval_ignored`` with its reason); a valid approval releases exactly
the waiting push intent and queues a resume of the checkpointed run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bugaboo.api.intake import Reply, WebhookAck
from bugaboo.api.queue import QueueError, RunQueue
from bugaboo.api.store import RunStatus, RunStore
from bugaboo.forge.client import ForgeError, ForgeReader
from bugaboo.gateway.intents import Approval, SqliteIntentStore
from bugaboo.log import get_logger
from bugaboo.trace.chain import TraceWriter

log = get_logger(__name__)

COMMAND = re.compile(r"^/bugaboo approve (run-[A-Za-z0-9-]{1,80})\s*$")
CanWrite = Callable[[str, str], Awaitable[bool]]


def parse_command(body: str) -> str | None:
    """The run ID if the comment's first line is exactly the approve command."""
    first = body.lstrip("﻿").split("\n", 1)[0].strip("\r")
    m = COMMAND.match(first)
    return m.group(1) if m else None


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _comment_fields(payload: dict[str, Any]) -> tuple[str, int | None, bool, str, str, str]:
    """(action, issue number, is a PR, comment body, sender login, repo full name)."""
    issue, comment = _obj(payload.get("issue")), _obj(payload.get("comment"))
    sender, repo = _obj(payload.get("sender")), _obj(payload.get("repository"))
    number = issue.get("number") if isinstance(issue.get("number"), int) else None
    is_pr = bool(issue.get("pull_request")) or payload.get("is_pull") is True
    return (
        str(payload.get("action", "")),
        number,
        is_pr,
        str(comment.get("body", "")),
        str(sender.get("login", "")),
        str(repo.get("full_name", "")),
    )


class Approvals:
    def __init__(
        self,
        store: RunStore,
        intents: SqliteIntentStore,
        *,
        queue: RunQueue,
        forge: ForgeReader,
        can_write: CanWrite,
        trace_dir: Path,
        bot_login: str,
        timeout_s: int,
    ) -> None:
        self.store = store
        self.intents = intents
        self.queue = queue
        self.forge = forge
        self.can_write = can_write
        self.trace_dir = trace_dir
        self.bot_login = bot_login
        self.timeout = timedelta(seconds=timeout_s)

    async def _trace(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        path = self.trace_dir / f"{run_id}.jsonl"
        if path.is_file():
            await asyncio.to_thread(TraceWriter(path, run_id).append, kind, "human_approval", data)

    async def _ignore(self, run_id: str | None, reason: str, sender: str) -> Reply:
        if run_id:
            await self._trace(run_id, "approval_ignored", {"reason": reason, "approver": sender})
        log.info("approval.ignored", run_id=run_id, reason=reason)
        return 202, WebhookAck(status="ignored", reason=reason, run_id=run_id)

    async def handle(self, body: bytes) -> Reply:  # noqa: PLR0911, PLR0912 - one per refusal reason
        try:
            payload = json.loads(body)
        except ValueError:
            return 400, WebhookAck(status="rejected", reason="input_invalid")
        if not isinstance(payload, dict):
            return 400, WebhookAck(status="rejected", reason="input_invalid")
        action, number, is_pr, text, sender, repo = _comment_fields(payload)
        run_id = parse_command(text)
        if run_id is None:
            return 202, WebhookAck(status="ignored", reason="not_a_command")
        if action != "created":
            return await self._ignore(run_id, "edited_or_deleted_comment", sender)
        if not sender or sender == self.bot_login:
            return await self._ignore(run_id, "own_comment", sender)
        run = await self.store.get(run_id)
        if run is None:
            return await self._ignore(None, "unknown_run", sender)
        if not is_pr or number != run.pr_number or repo != run.repo:
            return await self._ignore(run_id, "wrong_pr", sender)
        if run.status is not RunStatus.WAITING_APPROVAL:
            return await self._ignore(run_id, "not_waiting", sender)
        waiting = await self.intents.waiting_for(run_id)
        if waiting is None:
            return await self._ignore(run_id, "no_waiting_intent", sender)  # lapsed or cancelled
        intent, proposal = waiting
        if datetime.now(UTC) - intent.created_at > self.timeout:
            return await self._ignore(run_id, "expired", sender)
        try:
            head = (await self.forge.get_pull(run.repo, run.pr_number)).head_sha
            allowed = await self.can_write(run.repo, sender)
        except ForgeError:
            return await self._ignore(run_id, "forge_unavailable", sender)
        if head != run.head_sha or head != intent.head_sha:
            return await self._ignore(run_id, "head_moved", sender)
        if not allowed:
            return await self._ignore(run_id, "no_write_permission", sender)
        approval = Approval(
            run_id=run_id,
            intent_id=intent.intent_id,
            approver=sender,
            head_sha=head,
            diff_sha256=hashlib.sha256((proposal.diff or "").encode()).hexdigest(),
            approved_at=datetime.now(UTC),
        )
        if not await self.intents.approve(approval):
            return await self._ignore(run_id, "no_waiting_intent", sender)  # raced a lapse/kill
        await self._trace(
            run_id,
            "approval_granted",
            {
                "approver": sender,
                "intent_id": intent.intent_id,
                "head_sha": head,
                "diff_sha256": approval.diff_sha256,
            },
        )
        try:
            await self.queue.enqueue_resume(run_id, sender)
        except QueueError as exc:
            log.warning("approval.queue_failed", run_id=run_id, error=str(exc))
            return 503, WebhookAck(status="retry", reason="queue_unavailable", run_id=run_id)
        log.info("approval.granted", run_id=run_id, approver=sender)
        return 202, WebhookAck(status="approved", run_id=run_id)
