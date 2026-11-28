"""Taint-aware arguments: block URLs, commands and paths that appear only in untrusted text.

Build plan: WOW feature 2 ("argument taint") and "Injection-proof control flow".
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.rules import Decision


class TaintSources(BaseModel):
    """Untrusted strings seen in this run (PR body, comments, logs, file contents)."""

    model_config = ConfigDict(frozen=True)

    untrusted: tuple[str, ...] = ()
    trusted: tuple[str, ...] = ()


def check_tainted_args(args: tuple[str, ...], sources: TaintSources) -> Decision:
    """TAINTED_ARG: an argument token found only in untrusted text is denied."""
    raise NotImplementedError("TODO(C14)")
