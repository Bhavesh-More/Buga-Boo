"""``POST /tools/treg/search``: the worker's only way to reach Treg.

The api holds ``TREG_TOKEN``; the worker holds only the gateway secret and signs its request
the same way it signs gateway actions. The run must exist, the query is re-scrubbed here, and
calls and dollars per run are capped. Every outcome is written to the run's trace by the
worker; this route only answers.
"""

from __future__ import annotations

import hmac

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from bugaboo.api.store import RunStore
from bugaboo.config import Settings, TregMode
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.pipeline.quarantine import Source, scan
from bugaboo.tools.treg import MAX_QUERY, TregClient, TregError, TregResult

MAX_BODY = 4_000


class SearchRequest(BaseModel):
    run_id: str = Field(min_length=1, max_length=120)
    query: str = Field(min_length=1, max_length=MAX_QUERY + 20)


def register_research_routes(app: FastAPI, cfg: Settings, client: TregClient | None = None) -> None:
    spent: dict[str, tuple[int, float]] = {}  # run_id -> (calls, usd)
    treg = client or TregClient(cfg)

    @app.post("/tools/treg/search", response_model=TregResult)
    async def treg_search(request: Request) -> TregResult:
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(status_code=413, detail="request too large")
        expected = sign(cfg.gateway_secret.get_secret_value(), body)
        if not hmac.compare_digest(expected, request.headers.get(SIGNATURE_HEADER, "")):
            raise HTTPException(status_code=401, detail="bad signature")
        if cfg.treg_mode is TregMode.OFF:
            return TregResult(enabled=False, mode="off", note="TREG_MODE=off")
        try:
            req = SearchRequest.model_validate_json(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="invalid request") from exc
        store: RunStore = request.app.state.store
        if await store.get(req.run_id) is None:
            raise HTTPException(status_code=404, detail="unknown run")
        if scan(Source.TOOL_OUTPUT, req.query):
            raise HTTPException(
                status_code=422, detail="query refused: it looks like an instruction"
            )
        calls, usd = spent.get(req.run_id, (0, 0.0))
        if calls >= cfg.treg_max_calls_per_run or usd >= cfg.treg_budget_usd_per_run:
            return TregResult(mode=cfg.treg_mode.value, note="per-run Treg cap reached")
        spent[req.run_id] = (calls + 1, usd)  # count before the call: a failure still counts
        try:
            result = await treg.search(req.query)
        except TregError as exc:
            return TregResult(mode=cfg.treg_mode.value, query=req.query, note=str(exc))
        spent[req.run_id] = (calls + 1, usd + result.cost_usd)
        return result
