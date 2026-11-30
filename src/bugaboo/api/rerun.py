"""`/bugaboo rerun`: a maintainer asks for another run of a PR's current head.

A head normally gets one run (a redelivered webhook must never open a second one). A person can
ask again, three ways, all ending in ``Intake.open_and_queue`` with ``rerun=True``: reopening
the PR, ``bb run --force``, or this comment. A rerun is only opened when the head's last run is
FINISHED; a run that is queued, running or waiting for approval is never doubled.

The command is the whole first line of a new comment. The commenter is the webhook's
``sender.login`` (the forge's word, not the comment text), never the bot, and the forge must
confirm write permission. Everything else in the comment is ignored.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from bugaboo.api.approvals import comment_fields
from bugaboo.api.intake import Intake, Reply, WebhookAck
from bugaboo.api.store import NewRun
from bugaboo.forge.client import ForgeError, ForgeReader
from bugaboo.log import get_logger

log = get_logger(__name__)

COMMAND = re.compile(r"^/bugaboo rerun\s*$")
CanWrite = Callable[[str, str], Awaitable[bool]]


def is_rerun_command(body: str) -> bool:
    first = body.lstrip("﻿").split("\n", 1)[0].strip("\r")
    return COMMAND.match(first) is not None


class Rerun:
    def __init__(self, forge: ForgeReader, can_write: CanWrite, bot_login: str) -> None:
        self.forge = forge
        self.can_write = can_write
        self.bot_login = bot_login
        self.intake: Intake | None = None  # set once the intake exists (it calls this)

    @staticmethod
    def _ignored(reason: str) -> Reply:
        log.info("rerun.ignored", reason=reason)
        return 202, WebhookAck(status="ignored", reason=reason)

    async def handle(self, payload: dict[str, Any]) -> Reply:  # noqa: PLR0911 - one per reason
        action, number, is_pr, _text, sender, repo = comment_fields(payload)
        if action != "created":
            return self._ignored("edited_or_deleted_comment")
        if not sender or sender == self.bot_login:
            return self._ignored("own_comment")
        if not is_pr or number is None or not repo or self.intake is None:
            return self._ignored("not_a_pull_request")
        try:
            allowed = await self.can_write(repo, sender)
            pr = await self.forge.get_pull(repo, number)
        except ForgeError:
            return self._ignored("forge_unavailable")
        if not allowed:
            return self._ignored("no_write_permission")
        if pr.state != "open":
            return self._ignored("pr_not_open")
        new = NewRun(
            repo=repo,
            pr_number=pr.number,
            head_sha=pr.head_sha,
            base_sha=pr.base_sha,
            head_ref=pr.head_ref,
            base_ref=pr.base_ref,
            head_repo=pr.head_repo,
            author=pr.author,
            action="rerun_comment",
            rerun=True,
        )
        return await self.intake.open_and_queue(f"rerun-{uuid.uuid4()}", "issue_comment", new)
