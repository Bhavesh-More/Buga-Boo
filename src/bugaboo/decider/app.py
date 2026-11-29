"""The decider's HTTP API: ``/healthz``, ``/v1/decide``, ``/v1/injection``.

``create_app`` loads nothing at import; models load in the lifespan, so tests pass a fake
backend factory. Endpoints are plain ``def``: FastAPI runs them in a thread pool and ONNX
Runtime blocks.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from bugaboo.decider.backend_protocol import Backend
from bugaboo.decider.engine import Engine
from bugaboo.decider.schema import (
    DecideRequest,
    DecideResponse,
    Health,
    InjectionRequest,
    InjectionResponse,
)
from bugaboo.log import get_logger

PORT = 8090
MODELS_DIR = Path("/models")
MAX_BODY_BYTES = 256 * 1024

log = get_logger("bugaboo.decider")


def load_backend(models_dir: Path = MODELS_DIR) -> Backend:
    # Lazy on purpose: the backend needs numpy and onnxruntime, tests must not.
    from bugaboo.decider.backend import OnnxBackend  # noqa: PLC0415

    return OnnxBackend(models_dir)


def create_app(backend_factory: Callable[[], Backend] = load_backend) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.engine = Engine(backend_factory())
        log.info("decider.ready", models=[m.role for m in app.state.engine.backend.models])
        yield

    app = FastAPI(title="bugaboo-decider", lifespan=lifespan)

    @app.middleware("http")
    async def _limit_body(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method == "POST":
            declared = request.headers.get("content-length", "")
            if not declared.isdigit():
                return JSONResponse({"detail": "content-length required"}, status_code=411)
            if int(declared) > MAX_BODY_BYTES:
                return JSONResponse({"detail": "request body too large"}, status_code=413)
        return await call_next(request)

    @app.get("/healthz")
    def healthz(request: Request) -> Response:
        engine: Engine | None = getattr(request.app.state, "engine", None)
        if engine is None:
            return JSONResponse({"status": "error", "detail": "models not loaded"}, 503)
        try:
            report: Health = engine.health()
        except (RuntimeError, ValueError, OSError) as exc:
            log.exception("decider.health_failed", error=type(exc).__name__)
            return JSONResponse({"status": "error", "detail": "inference failed"}, 503)
        return JSONResponse(report.model_dump(mode="json"))

    @app.post("/v1/decide")
    def decide(req: DecideRequest, request: Request) -> DecideResponse:
        engine: Engine = request.app.state.engine
        return engine.decide(req)

    @app.post("/v1/injection")
    def injection(req: InjectionRequest, request: Request) -> InjectionResponse:
        engine: Engine = request.app.state.engine
        return engine.injection(req)

    return app


app = create_app()
