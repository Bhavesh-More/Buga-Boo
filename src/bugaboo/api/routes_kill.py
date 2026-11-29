"""Kill switch endpoints: ``POST /kill`` (pause, stop, revoke) and ``POST /kill/resume``.

Build plan: "Kill levels" and the monitor's Kill button (C26). Engaging a kill needs no key:
it only makes the system safer, and the operator's button must work without one. Resuming
makes it less safe, so it must be signed with ``GATEWAY_SECRET``.
"""

from __future__ import annotations

import hmac

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from bugaboo.api.store import RunStatus
from bugaboo.config import Settings
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.kill.switch import KillLevel, KillResult, KillState, KillSwitch


class KillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: KillLevel = KillLevel.STOP
    run_id: str | None = None
    # Who pressed it, recorded in the trace. An engage only makes things safer, so the label
    # needs no proof; the auto rules (K-001..K-005) name themselves.
    actor: str = Field(default="api", pattern=r"^(cli|monitor|api|auto:K-00[1-5])$")


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = None


class KillStatus(BaseModel):
    engaged: KillState | None


def register_kill_routes(app: FastAPI, cfg: Settings) -> None:
    @app.post("/kill", response_model=KillResult)
    async def kill(body: KillRequest, request: Request) -> KillResult:
        switch: KillSwitch = request.app.state.kill_switch
        return await switch.engage(body.level, body.run_id, body.actor)

    @app.get("/kill", response_model=KillStatus)
    async def kill_status(request: Request, run_id: str | None = None) -> KillStatus:
        switch: KillSwitch = request.app.state.kill_switch
        return KillStatus(engaged=await switch.store.get(run_id))

    @app.post("/kill/resume", response_model=KillStatus)
    async def resume(request: Request) -> KillStatus:
        raw = await request.body()
        expected = sign(cfg.gateway_secret.get_secret_value(), raw)
        if not hmac.compare_digest(expected, request.headers.get(SIGNATURE_HEADER, "")):
            raise HTTPException(status_code=401, detail="resume must be signed")
        body = ResumeRequest.model_validate_json(raw or b"{}")
        if body.run_id is not None:
            run = await request.app.state.store.get(body.run_id)
            if run is not None and run.status is RunStatus.FINISHED:
                raise HTTPException(
                    status_code=409,
                    detail=f"{body.run_id} already ended ({run.outcome}): a stopped run "
                    "cannot be resumed; push again for a new run",
                )
        switch: KillSwitch = request.app.state.kill_switch
        return KillStatus(engaged=await switch.resume(body.run_id))
