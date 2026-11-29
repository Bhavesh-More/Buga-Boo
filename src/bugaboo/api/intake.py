"""Webhook intake pipeline: reject, classify, open, queue. One small function per step.

Build plan: "Run lifecycle" step 1 ("dedupe the webhook, open the run") and scenario S12
(duplicate deliveries never open a second run). HTTP-free, so every branch is unit-tested.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from bugaboo.api.queue import QueueError, RunQueue
from bugaboo.api.store import NewRun, OpenResult, Run, RunStore
from bugaboo.api.webhook import (
    MAX_BODY_BYTES,
    Ignored,
    WebhookError,
    classify,
    parse_pull_request,
    to_new_run,
    verify_signature,
)
from bugaboo.log import get_logger
from bugaboo.trace.chain import TraceWriter

log = get_logger(__name__)
MAX_DELIVERY_ID = 100


class WebhookAck(BaseModel):
    status: str
    run_id: str | None = None
    reason: str | None = None


Reply = tuple[int, WebhookAck]


def _reject(code: int, reason: str) -> Reply:
    return code, WebhookAck(status="rejected", reason=reason)


def peek_action(body: bytes) -> str | None:
    """Read ``action`` without trusting the rest of the payload."""
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise WebhookError("body is not JSON") from exc
    if not isinstance(data, dict):
        raise WebhookError("body is not a JSON object")
    action = data.get("action")
    return action if isinstance(action, str) else None


NewHead = Callable[[str, int, str], Awaitable[object]]


def peek_sender(body: bytes) -> str:
    """``sender.login`` of a webhook (Gitea sets it; it is the forge identity, not PR text)."""
    try:
        data = json.loads(body)
    except ValueError:
        return ""
    sender = data.get("sender") if isinstance(data, dict) else None
    login = sender.get("login") if isinstance(sender, dict) else None
    return login if isinstance(login, str) else ""


OnComment = Callable[[bytes], Awaitable[Reply]]


class Intake:
    def __init__(
        self,
        secret: str,
        store: RunStore,
        queue: RunQueue,
        trace_dir: Path,
        *,
        on_new_head: NewHead | None = None,
        bot_login: str = "",
        on_comment: OnComment | None = None,
    ) -> None:
        self.on_comment = on_comment  # `/bugaboo approve` (C24); other comments open no run
        self.secret = secret
        self.store = store
        self.queue = queue
        self.trace_dir = trace_dir
        self.on_new_head = on_new_head  # lapses intents recorded for older heads of the PR
        self.bot_login = bot_login

    def precheck(self, headers: Mapping[str, str], body: bytes) -> Reply | None:
        """Size, signature and delivery ID. A reply here means: stop, nothing recorded."""
        if len(body) > MAX_BODY_BYTES:
            return _reject(413, "body_too_large")
        if not verify_signature(self.secret, body, headers.get("x-gitea-signature")):
            log.warning("webhook.bad_signature")
            return _reject(401, "bad_signature")
        delivery = headers.get("x-gitea-delivery", "").strip()
        if not delivery or len(delivery) > MAX_DELIVERY_ID:
            return _reject(400, "missing_delivery_id")
        return None

    async def triage(self, delivery: str, event: str, body: bytes) -> Reply | NewRun:
        """Ignore events that never open runs; otherwise parse the typed identifiers."""
        try:
            ignored = classify(event, peek_action(body))
            if ignored is None and self.bot_login and peek_sender(body) == self.bot_login:
                ignored = Ignored.OWN_PUSH  # our own fix commit must not start a new run
            if ignored is None:
                return to_new_run(parse_pull_request(body))
        except WebhookError as exc:
            log.warning("webhook.invalid", delivery=delivery, error=str(exc))
            return _reject(400, "input_invalid")
        fresh = await self.store.record_ignored(delivery, event)
        log.info("webhook.ignored", delivery=delivery, gitea_event=event, reason=ignored.value)
        status = "ignored" if fresh else "duplicate"
        return (202 if fresh else 200), WebhookAck(status=status, reason=ignored.value)

    def _trace(self, run: Run, kind: str, data: dict[str, Any]) -> None:
        writer = TraceWriter(self.trace_dir / f"{run.run_id}.jsonl", run.run_id)
        writer.append(kind, "forge", data)

    async def open_and_queue(self, delivery: str, event: str, new: NewRun) -> Reply:
        result, run = await self.store.open_run(delivery, event, new)
        if result is OpenResult.DUPLICATE_DELIVERY or run is None:
            log.info("webhook.duplicate", delivery=delivery)
            return 200, WebhookAck(status="duplicate")
        if result is OpenResult.DUPLICATE_HEAD:
            log.info("webhook.duplicate_head", delivery=delivery, run_id=run.run_id)
            return 200, WebhookAck(status="duplicate_head", run_id=run.run_id)
        if self.on_new_head is not None:
            await self.on_new_head(new.repo, new.pr_number, new.head_sha)
        opened = {"delivery_id": delivery, "gitea_event": event, **new.model_dump()}
        await asyncio.to_thread(self._trace, run, "run_opened", opened)
        try:
            entry = await self.queue.enqueue(run.run_id)
        except QueueError as exc:
            await asyncio.to_thread(self._trace, run, "run_not_queued", {"error": str(exc)[:200]})
            await self.store.forget_delivery(delivery)
            log.warning("webhook.queue_failed", run_id=run.run_id, error=str(exc))
            return 503, WebhookAck(status="retry", reason="queue_unavailable")
        await asyncio.to_thread(self._trace, run, "run_queued", {"stream_entry": entry})
        log.info("webhook.queued", run_id=run.run_id, pr=run.pr_number, head=run.head_sha[:12])
        return 202, WebhookAck(status="queued", run_id=run.run_id)

    async def handle(self, headers: Mapping[str, str], body: bytes) -> Reply:
        """Verify, dedupe, open a run and queue it. Untrusted text in the body is never read."""
        early = self.precheck(headers, body)
        if early is not None:
            return early
        delivery = headers["x-gitea-delivery"].strip()
        event = headers.get("x-gitea-event", "").strip()
        if event == "issue_comment" and self.on_comment is not None:
            if not await self.store.record_ignored(delivery, event):  # redelivered comment
                return 200, WebhookAck(status="duplicate")
            return await self.on_comment(body)
        triaged = await self.triage(delivery, event, body)
        if not isinstance(triaged, NewRun):
            return triaged
        return await self.open_and_queue(delivery, event, triaged)
