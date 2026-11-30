"""ASGI app factory.

Build plan: "Technical architecture" (Backend) and "Live monitor with cost meter" (SSE stream).
Live: ``/healthz``, ``/webhook/gitea``, ``/runs``, ``/events`` (SSE, C25), ``/ledger``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from bugaboo import __version__
from bugaboo.api.approvals import Approvals, comment_fields
from bugaboo.api.events import SOCKET_TIMEOUT_S as EVENTS_SOCKET_TIMEOUT_S
from bugaboo.api.events import EventSource, MemoryEventSource, RedisEventSource, stream
from bugaboo.api.intake import Intake, Reply, WebhookAck
from bugaboo.api.ledger import Ledger, RunCost, ledger, run_cost
from bugaboo.api.queue import RedisRunQueue, RunQueue
from bugaboo.api.rerun import Rerun, is_rerun_command
from bugaboo.api.routes_gateway import register_gateway_routes
from bugaboo.api.routes_kill import register_kill_routes
from bugaboo.api.routes_research import register_research_routes
from bugaboo.api.routes_runs import register_run_routes
from bugaboo.api.store import Run, RunStatus, RunStore, SqliteRunStore
from bugaboo.api.webhook import MAX_BODY_BYTES
from bugaboo.config import Settings, get_settings
from bugaboo.forge.client import ForgeReader, GiteaClient, token_from_settings
from bugaboo.gateway.executors import Executor, ForgeExecutor
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import SqliteIntentStore
from bugaboo.kill.auto import stop_via_switch
from bugaboo.kill.revoke import ForgeRevoker
from bugaboo.kill.switch import KillStore, KillSwitch, MemoryKillStore, RedisKillStore, Revoker
from bugaboo.log import configure_logging, get_logger
from bugaboo.trace import bus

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


@dataclass
class Injected:
    """Test seams. Anything left None is built from settings."""

    pinger: Pinger | None = None
    store: RunStore | None = None
    queue: RunQueue | None = None
    forge: ForgeReader | None = None
    executor: Executor | None = None
    kill: KillStore | None = None
    events: EventSource | None = None


def _forge_of(executor: Executor) -> GiteaClient | None:
    """The token-holding client of a (possibly injected) forge executor."""
    return executor.forge if isinstance(executor, ForgeExecutor) else None


def _read_token(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _wire_intake(
    app: FastAPI,
    cfg: Settings,
    forge: ForgeReader,
    writer: GiteaClient | None,
    stack: AsyncExitStack,
) -> None:
    """Webhook intake, with `/bugaboo approve` comments routed to the approval checks (C24)."""
    permission_client: ForgeReader = writer if writer is not None else forge
    checker = _read_token(cfg.permission_token_file)
    if checker:  # read-only admin token: Gitea shows other users' permissions only to admins
        reader = GiteaClient(cfg.gitea_url, checker)
        stack.push_async_callback(reader.aclose)
        permission_client = reader

    async def can_write(repo: str, user: str) -> bool:
        return await permission_client.user_can_write(repo, user)

    app.state.can_write = can_write
    app.state.approvals = Approvals(
        app.state.store,
        app.state.gateway.intents,
        queue=app.state.queue,
        forge=forge,
        can_write=can_write,
        trace_dir=cfg.trace_dir,
        bot_login=cfg.gitea_bot_user,
        timeout_s=cfg.approval_timeout_s,
    )
    rerun = Rerun(forge, can_write, cfg.gitea_bot_user)

    approvals = app.state.approvals

    async def on_comment(body: bytes) -> Reply:
        """`/bugaboo rerun` re-runs the head; everything else goes to the approval checks."""
        try:
            payload = json.loads(body)
        except ValueError:
            return await approvals.handle(body)  # type: ignore[no-any-return]
        if isinstance(payload, dict) and is_rerun_command(comment_fields(payload)[3]):
            return await rerun.handle(payload)
        return await approvals.handle(body)  # type: ignore[no-any-return]

    app.state.intake = Intake(
        cfg.webhook_secret.get_secret_value(),
        app.state.store,
        app.state.queue,
        cfg.trace_dir,
        on_new_head=app.state.gateway.lapse_for_new_head,
        bot_login=cfg.gitea_bot_user,
        on_comment=on_comment,
    )
    rerun.intake = app.state.intake


async def _reconcile(gateway: Gateway, reader: ForgeReader) -> None:
    """A write caught mid-flight by the last shutdown has an unknown outcome: ask the forge."""

    async def message_of(repo: str, sha: str) -> str | None:
        getter = getattr(reader, "get_commit_message", None)
        return await getter(repo, sha) if getter is not None else None

    try:
        await gateway.reconcile(message_of)
    except Exception as exc:  # noqa: BLE001 - never block startup; the intents stay OUTCOME_UNKNOWN
        log.warning("gateway.reconcile_failed", error=type(exc).__name__)


def _build_kill_switch(
    app: FastAPI,
    cfg: Settings,
    kill_store: KillStore,
    executor: Executor,
    writer: GiteaClient | None,
) -> KillSwitch:
    run_store = app.state.store

    async def active_runs() -> list[str]:
        live = {RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.WAITING_APPROVAL}
        return [r.run_id for r in await run_store.list_recent(200) if r.status in live]

    revoker: Revoker | None = None
    if isinstance(executor, ForgeExecutor) and writer is not None:
        revoker = ForgeRevoker(executor, writer, cfg.forge_token_file, cfg.gitea_bot_user)
    elif hasattr(executor, "drop_token"):  # test executors

        async def drop() -> str:
            executor.drop_token()
            return "token dropped"

        revoker = drop
    return KillSwitch(
        kill_store,
        app.state.gateway.intents,
        cfg.trace_dir,
        active_runs=active_runs,
        revoker=revoker,
    )


async def _open(app: FastAPI, cfg: Settings, inj: Injected, stack: AsyncExitStack) -> None:
    """Build app.state; everything opened here is closed by ``stack``."""
    ping, run_queue, kill_store = inj.pinger, inj.queue, inj.kill
    if kill_store is None and (ping is not None or run_queue is not None):
        kill_store = MemoryKillStore()  # injected test seams: no Redis behind them
    if ping is None or run_queue is None or kill_store is None:
        client = aioredis.from_url(cfg.redis_url)
        stack.push_async_callback(client.aclose)
        ping = ping or _redis_pinger(client)
        events_client = aioredis.from_url(cfg.redis_url, socket_timeout=EVENTS_SOCKET_TIMEOUT_S)
        stack.push_async_callback(events_client.aclose)
        app.state.event_source = RedisEventSource(events_client)
        sync = redis.Redis.from_url(cfg.redis_url, socket_timeout=2)
        stack.callback(sync.close)
        stack.callback(bus.install(bus.RedisPublisher(sync)))
        run_queue = run_queue or RedisRunQueue(client)
        kill_store = kill_store or RedisKillStore(client)
    if not hasattr(app.state, "event_source"):
        app.state.event_source = inj.events or MemoryEventSource()
    app.state.ping = ping
    app.state.queue = run_queue
    app.state.store = inj.store or SqliteRunStore(cfg.sqlite_path)
    forge = inj.forge
    if forge is None:  # read-only, token-less: the token is for the gateway's writes only
        reader = GiteaClient(cfg.gitea_url, None)
        stack.push_async_callback(reader.aclose)
        forge = reader
    app.state.forge = forge
    executor = inj.executor
    writer: GiteaClient | None = None
    if executor is None:  # the gateway is the only component given the forge token
        token = token_from_settings(cfg)
        writer = GiteaClient(cfg.gitea_url, token)
        stack.push_async_callback(writer.aclose)
        executor = ForgeExecutor(writer, cfg.gitea_url, token)
    reader_forge = forge

    async def head_of(repo: str, pr_number: int) -> str:
        return (await reader_forge.get_pull(repo, pr_number)).head_sha

    app.state.gateway = Gateway(
        SqliteIntentStore(cfg.sqlite_path),
        executor,
        cfg.trace_dir,
        head_of=head_of,
        kill=kill_store,
    )
    await _reconcile(app.state.gateway, reader_forge)
    app.state.kill_switch = _build_kill_switch(app, cfg, kill_store, executor, writer)
    app.state.gateway.auto_stop = stop_via_switch(app.state.kill_switch)  # K-001, K-002
    _wire_intake(app, cfg, forge, writer or _forge_of(executor), stack)


def create_app(
    settings: Settings | None = None,
    *,
    pinger: Pinger | None = None,
    store: RunStore | None = None,
    queue: RunQueue | None = None,
    forge: ForgeReader | None = None,
    executor: Executor | None = None,
    kill: KillStore | None = None,
    events: EventSource | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    inj = Injected(
        pinger=pinger,
        store=store,
        queue=queue,
        forge=forge,
        executor=executor,
        kill=kill,
        events=events,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(cfg.log_level, json=cfg.log_json)
        async with AsyncExitStack() as stack:
            await _open(app, cfg, inj, stack)
            log.info("api.start", mode=cfg.bb_mode.value, version=__version__)
            yield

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
    async def sse_events(
        request: Request,
        run_id: Annotated[str | None, Query(pattern=r"^run-[A-Za-z0-9-]{1,80}$")] = None,
    ) -> EventSourceResponse:
        """Live trace events (SSE): ``hello``, then ``trace``/``cost`` messages; resumable with
        ``Last-Event-ID``; optional ``run_id`` filter."""
        source: EventSource = request.app.state.event_source

        async def gen() -> AsyncIterator[dict[str, str]]:
            yield {"event": "hello", "data": json.dumps({"mode": cfg.bb_mode.value})}
            async for message in stream(
                source, run_id=run_id, last_event_id=request.headers.get("last-event-id")
            ):
                yield message

        return EventSourceResponse(gen())

    @app.get("/ledger", response_model=Ledger)
    async def get_ledger(limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> Ledger:
        return await asyncio.to_thread(ledger, cfg.trace_dir, limit)

    @app.get("/runs/{run_id}/cost", response_model=RunCost)
    async def get_run_cost(run_id: str) -> RunCost:
        path = cfg.trace_dir / f"{run_id}.jsonl"
        if not run_id.startswith("run-") or "/" in run_id or not path.is_file():
            raise HTTPException(status_code=404, detail="trace not found")
        return await asyncio.to_thread(run_cost, path)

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
    register_gateway_routes(app, cfg)
    register_research_routes(app, cfg)
    register_kill_routes(app, cfg)

    return app


def main() -> None:
    import uvicorn  # noqa: PLC0415 - keep import cost out of tests

    cfg = get_settings()
    uvicorn.run(create_app(cfg), host=cfg.api_host, port=cfg.api_port, log_config=None)
