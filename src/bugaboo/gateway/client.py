"""Worker-side client for the Tool Gateway (``POST /gateway/actions`` on the API).

Build plan: "Technical architecture" (the orchestrator proposes, the gateway executes). The
worker holds only ``GATEWAY_SECRET`` to sign requests, never the forge token.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Protocol

import httpx

from bugaboo.forge.client import ForgeError
from bugaboo.gateway.actions import ActionProposal
from bugaboo.gateway.gateway import GatewayResult

SIGNATURE_HEADER = "x-bugaboo-gateway-signature"


class GatewayError(ForgeError):
    """The gateway could not be reached or rejected the request (maps to an infra refusal)."""


class GatewayPort(Protocol):
    async def submit(self, proposal: ActionProposal) -> GatewayResult: ...


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class GatewayClient:
    def __init__(
        self, base_url: str, secret: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._secret = secret
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=180.0, transport=transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def submit(self, proposal: ActionProposal) -> GatewayResult:
        body = proposal.model_dump_json().encode()
        headers = {"content-type": "application/json", SIGNATURE_HEADER: sign(self._secret, body)}
        try:
            resp = await self._http.post("/gateway/actions", content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise GatewayError(f"gateway unreachable: {type(exc).__name__}") from exc
        if resp.status_code != 200:  # noqa: PLR2004
            raise GatewayError(
                f"gateway HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code
            )
        return GatewayResult.model_validate_json(resp.content)
