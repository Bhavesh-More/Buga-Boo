"""Worker-side client for ``POST /tools/treg/search``. Holds only the gateway secret."""

from __future__ import annotations

import json
from typing import Protocol

import httpx

from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.tools.treg import TregResult


class ResearchPort(Protocol):
    async def search(self, run_id: str, query: str) -> TregResult: ...


class ResearchClient:
    def __init__(
        self, base_url: str, secret: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._secret = secret
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=15.0, transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def search(self, run_id: str, query: str) -> TregResult:
        body = json.dumps({"run_id": run_id, "query": query}).encode()
        headers = {"content-type": "application/json", SIGNATURE_HEADER: sign(self._secret, body)}
        try:
            resp = await self._http.post("/tools/treg/search", content=body, headers=headers)
        except httpx.HTTPError as exc:
            return TregResult(enabled=False, note=f"research unavailable: {type(exc).__name__}")
        if resp.status_code != 200:  # noqa: PLR2004
            return TregResult(enabled=False, note=f"research refused: HTTP {resp.status_code}")
        return TregResult.model_validate_json(resp.content)
