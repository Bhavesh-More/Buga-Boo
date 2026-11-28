"""Kill switch endpoints: ``POST /kill`` (pause, stop, revoke) and ``POST /kill/resume``.

Build plan: "Kill levels" and the monitor's Kill button (C26). Engaging a kill needs no key:
it only makes the system safer, and the operator's button must work without one. Resuming
makes it less safe, so it must be signed with ``GATEWAY_SECRET``.
"""

from __future__ import annotations

import hmac

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from bugaboo.config import Settings
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.kill.switch import KillLevel, KillResult, KillState, KillSwitch


class KillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: KillLevel = KillLevel.STOP
    run_id: str | None = None


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = None


class KillStatus(BaseModel):
    engaged: KillState | None


def register_kill_routes(app: FastAPI, cfg: Settings) -> None:
    @app.post("/kill", response_model=KillResult)
    async def kill(body: KillRequest, request: Request) -> KillResult:
        switch: KillSwitch = request.app.state.kill_switch
        return await switch.engage(body.level, body.run_id)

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
        switch: KillSwitch = request.app.state.kill_switch
        return KillStatus(engaged=await switch.resume(body.run_id))
