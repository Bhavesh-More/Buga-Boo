"""Worker loop: picks runs off the queue and drives the pipeline graph in an asyncio TaskGroup.

Build plan: "Technical architecture" ("asyncio task groups give clean cancellation of all
workers") and WOW feature 4 (kill cancels the task tree). C00: heartbeat only.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from bugaboo.config import get_settings
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)

HEARTBEAT_FILE = Path("/tmp/bugaboo-worker-heartbeat")  # noqa: S108 - container-local liveness file
HEARTBEAT_EVERY_S = 5.0
HEARTBEAT_STALE_S = 30.0


async def heartbeat(path: Path = HEARTBEAT_FILE) -> None:
    while True:
        await asyncio.to_thread(path.write_text, str(time.time()), encoding="utf-8")
        await asyncio.sleep(HEARTBEAT_EVERY_S)


async def consume_runs() -> None:
    """TODO(C07): XREADGROUP runs from Redis and execute ``build_graph()`` per run."""
    await asyncio.Event().wait()


async def amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log.info("worker.start", mode=settings.bb_mode.value)
    async with asyncio.TaskGroup() as tg:
        tg.create_task(heartbeat())
        tg.create_task(consume_runs())


def is_healthy(path: Path = HEARTBEAT_FILE, now: float | None = None) -> bool:
    try:
        beat = float(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    return ((now or time.time()) - beat) < HEARTBEAT_STALE_S


def main() -> None:
    asyncio.run(amain())
