"""Every trace event the code writes during tests must use a registered kind (feature 0.6)."""

from __future__ import annotations

from typing import Any

import pytest

from bugaboo.trace import chain
from bugaboo.trace.types import is_known


@pytest.fixture(autouse=True)
def _trace_kinds_are_registered(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker("trace_kinds_unchecked"):
        return
    original = chain.TraceWriter.append

    def checked(
        self: chain.TraceWriter, kind: str, actor: str, data: dict[str, Any]
    ) -> chain.TraceEvent:
        if not is_known(kind):
            pytest.fail(
                f"unregistered trace kind {kind!r}: add it to bugaboo.trace.types.EVENT_TYPES"
            )
        return original(self, kind, actor, data)

    monkeypatch.setattr(chain.TraceWriter, "append", checked)
