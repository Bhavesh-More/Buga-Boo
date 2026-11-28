"""ASGI app factory.

Build plan: "Technical architecture" (Backend) and "Live monitor with cost meter" (SSE stream).
Only ``/healthz`` and the hello/heartbeat SSE stream are live in C00; the rest are typed stubs.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as aioredis
from fastapi import FastAPI, Request, Response, status
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from bugaboo import __version__
from bugaboo.config import Settings, get_settings
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)

Pinger = Callable[[], Awaitable[bool]]


class Health(BaseModel):
    status: str
    mode: str
    version: str
    redis: str
    forge_token: str


class NotImplementedBody(BaseModel):
    detail: str


def _redis_pinger(client: aioredis.Redis) -> Pinger:
    async def ping() -> bool:
        try:
            return bool(await client.ping())
        except (aioredis.RedisError, OSError):
            return False

    return ping


def _forge_token_state(settings: Settings) -> str:
    if settings.forge_token is not None or settings.forge_token_file.is_file():
        return "present"
    return "missing"


def create_app(settings: Settings | None = None, pinger: Pinger | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(cfg.log_level, json=cfg.log_json)
        client: aioredis.Redis | None = None
        if pinger is None:
            client = aioredis.from_url(cfg.redis_url)
            app.state.ping = _redis_pinger(client)
        else:
            app.state.ping = pinger
        log.info("api.start", mode=cfg.bb_mode.value, version=__version__)
        try:
            yield
        finally:
            if client is not None:
                await client.aclose()

    app = FastAPI(title="Bugaboo API", version=__version__, lifespan=lifespan)

    @app.get("/healthz", response_model=Health)
    async def healthz(request: Request, response: Response) -> Health:
        redis_ok = await request.app.state.ping()
        if not redis_ok:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Health(
            status="ok" if redis_ok else "degraded",
            mode=cfg.bb_mode.value,
            version=__version__,
            redis="ok" if redis_ok else "down",
            forge_token=_forge_token_state(cfg),
        )

    @app.get("/events")
    async def events() -> EventSourceResponse:
        """SSE stream for the monitor. C00: hello + heartbeat. TODO(C25): Redis stream fan-out."""

        async def gen() -> AsyncIterator[dict[str, Any]]:
            yield {"event": "hello", "data": f'{{"mode":"{cfg.bb_mode.value}"}}'}
            while True:
                await asyncio.sleep(15)
                yield {"event": "heartbeat", "data": "{}"}

        return EventSourceResponse(gen())

    @app.post("/webhook/gitea", status_code=status.HTTP_501_NOT_IMPLEMENTED)
    async def webhook_gitea() -> NotImplementedBody:
        """TODO(C03): HMAC check, dedupe, open run."""
        return NotImplementedBody(detail="TODO(C03)")

    @app.get("/runs", status_code=status.HTTP_501_NOT_IMPLEMENTED)
    async def list_runs() -> NotImplementedBody:
        """TODO(C03): list runs from SQLite."""
        return NotImplementedBody(detail="TODO(C03)")

    return app


def main() -> None:
    import uvicorn  # noqa: PLC0415 - keep import cost out of tests

    cfg = get_settings()
    uvicorn.run(create_app(cfg), host=cfg.api_host, port=cfg.api_port, log_config=None)
