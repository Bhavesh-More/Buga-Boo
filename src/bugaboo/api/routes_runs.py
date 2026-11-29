"""Run routes: manual trigger, list, get, and the run's trace.

Build plan: "Technical architecture" (run API).
"""

from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bugaboo.api.intake import WebhookAck
from bugaboo.api.manual import ManualRun, open_manual_run
from bugaboo.api.store import Run
from bugaboo.config import Settings
from bugaboo.trace.chain import TraceEvent, verify_chain


class RunTraceView(BaseModel):
    run_id: str
    chain_ok: bool
    events: list[TraceEvent]


def register_run_routes(app: FastAPI, cfg: Settings) -> None:
    @app.post("/runs", response_model=WebhookAck, status_code=status.HTTP_202_ACCEPTED)
    async def create_run(request: Request, body: ManualRun) -> JSONResponse:
        """Manual trigger (``bb run``): same dedupe and queue path as a webhook."""
        code, ack = await open_manual_run(
            body, cfg, request.app.state.forge, request.app.state.intake
        )
        return JSONResponse(status_code=code, content=ack.model_dump(exclude_none=True))

    @app.get("/runs/{run_id}/proof")
    async def get_run_proof(run_id: str) -> JSONResponse:
        """The run's proof bundle (verified fixes only): `bb verify` it offline."""
        path = cfg.proof_dir / f"{run_id}.json"
        if not run_id.startswith("run-") or "/" in run_id or not path.is_file():
            raise HTTPException(status_code=404, detail="no proof bundle for this run")
        return JSONResponse(json.loads(path.read_text(encoding="utf-8")))

    @app.get("/runs/{run_id}/trace", response_model=RunTraceView)
    async def get_run_trace(run_id: str) -> RunTraceView:
        path = cfg.trace_dir / f"{run_id}.jsonl"
        if not run_id.startswith("run-") or "/" in run_id or not path.is_file():
            raise HTTPException(status_code=404, detail="trace not found")
        report = await asyncio.to_thread(verify_chain, path)
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        events = [TraceEvent.model_validate_json(line) for line in text.splitlines() if line]
        return RunTraceView(run_id=run_id, chain_ok=report.ok, events=events)

    @app.get("/runs/{run_id}", response_model=Run)
    async def get_run(request: Request, run_id: str) -> Run:
        run: Run | None = await request.app.state.store.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run
