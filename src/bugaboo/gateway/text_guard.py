"""Outgoing text guard for every public comment.

Build plan: "Standing out (v3)" build notes ("Hijack findings and outgoing text").
"""

from __future__ import annotations

from bugaboo.gateway.rules import Decision


def check_outgoing_text(body: str, *, pr_author: str) -> Decision:
    """TEXT_MENTION (no @mention except the PR author) and TEXT_INTERNAL (no internal words)."""
    raise NotImplementedError("TODO(C19)")
