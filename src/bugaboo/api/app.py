"""ASGI app factory.

Build plan: "Technical architecture" (Backend) and "Live monitor with cost meter" (SSE stream).
Live: ``/healthz``, ``/webhook/gitea`` (C03), ``/runs`` (C03), hello/heartbeat SSE.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

import redis.asyncio as aioredis
from fastapi import FastAPI, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from bugaboo import __version__
from bugaboo.api.intake import Intake, WebhookAck
from bugaboo.api.queue import RedisRunQueue, RunQueue
from bugaboo.api.routes_runs import register_run_routes
from bugaboo.api.store import Run, RunStore, SqliteRunStore
from bugaboo.api.webhook import MAX_BODY_BYTES
from bugaboo.config import Settings, get_settings
from bugaboo.forge.client import ForgeReader, GiteaClient
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)

Pinger = Callable[[], Awaitable[bool]]


class Health(BaseModel):
    status: str
    mode: str
    version: str
    redis: str
    forge_token: str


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


def create_app(
    settings: Settings | None = None,
    pinger: Pinger | None = None,
    store: RunStore | None = None,
    queue: RunQueue | None = None,
    forge: ForgeReader | None = None,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(cfg.log_level, json=cfg.log_json)
        client: aioredis.Redis | None = None
        ping, run_queue = pinger, queue
        if ping is None or run_queue is None:
            client = aioredis.from_url(cfg.redis_url)
            ping = ping or _redis_pinger(client)
            run_queue = run_queue or RedisRunQueue(client)
        app.state.ping = ping
        app.state.queue = run_queue
        app.state.store = store or SqliteRunStore(cfg.sqlite_path)
        # Read-only, token-less: the token is for the gateway's writes only (C11).
        own_forge = GiteaClient(cfg.gitea_url, None) if forge is None else None
        app.state.forge = forge or own_forge
        app.state.intake = Intake(
            cfg.webhook_secret.get_secret_value(), app.state.store, app.state.queue, cfg.trace_dir
        )
        log.info("api.start", mode=cfg.bb_mode.value, version=__version__)
        try:
            yield
        finally:
            if client is not None:
                await client.aclose()
            if own_forge is not None:
                await own_forge.aclose()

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

    @app.post(
        "/webhook/gitea",
        response_model=WebhookAck,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            200: {"description": "duplicate delivery or same head SHA, nothing queued"},
            400: {"description": "malformed event (INPUT_INVALID)"},
            401: {"description": "missing or bad signature"},
            413: {"description": "body too large"},
            503: {"description": "run could not be queued; redeliver"},
        },
    )
    async def webhook_gitea(request: Request) -> JSONResponse:
        declared = request.headers.get("content-length", "0")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"status": "rejected"})
        intake: Intake = request.app.state.intake
        code, ack = await intake.handle(request.headers, await request.body())
        return JSONResponse(status_code=code, content=ack.model_dump(exclude_none=True))

    @app.get("/runs", response_model=list[Run])
    async def list_runs(
        request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 50
    ) -> list[Run]:
        runs: list[Run] = await request.app.state.store.list_recent(limit)
        return runs

    register_run_routes(app, cfg)

    return app


def main() -> None:
    import uvicorn  # noqa: PLC0415 - keep import cost out of tests

    cfg = get_settings()
    uvicorn.run(create_app(cfg), host=cfg.api_host, port=cfg.api_port, log_config=None)
