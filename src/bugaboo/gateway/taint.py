"""Taint-aware arguments: block URLs, commands and secret references that come only from
untrusted text.

Build plan: WOW feature 2 ("argument taint: any URL, command or path that appears only in
untrusted text is blocked") and "Injection-proof control flow". Untrusted text here is the PR
title, body and the humans' comments, fetched by the API itself (never sent by the caller).
"Trusted" is what the repository already contains around the edit: the diff's context and
removed lines. A token the PR conversation asked for, that the code did not already have, is
denied.
"""

from __future__ import annotations

import re

from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.rules import Decision, RuleId
from bugaboo.pipeline.quarantine import normalize

_URL = re.compile(r"\b(?:https?|ftp|wss?)://[^\s'\"`<>)\]]+")
_COMMAND = re.compile(
    r"\b(?:curl|wget|nc|ncat|bash\s+-c|sh\s+-c|powershell|iwr|invoke-webrequest|eval|exec)\b[^\n]{0,80}"
)
_SECRET_REF = re.compile(
    r"\$\{\{\s*secrets\.[a-z_]+\s*\}\}|\$\{?[a-z_]*(?:token|secret|password|api_?key)[a-z_]*\}?"
    r"|os\.environ(?:\.get)?\s*[\[(]\s*['\"][a-z_]*(?:token|secret|password|key)[a-z_]*['\"]"
)
MIN_COMMAND = 8


def _tokens(text: str) -> set[str]:
    norm = normalize(text)
    found = {m.group(0).rstrip(".,;:") for m in _URL.finditer(norm)}
    found |= {m.group(0) for m in _SECRET_REF.finditer(norm)}
    found |= {
        " ".join(m.group(0).split())
        for m in _COMMAND.finditer(norm)
        if len(m.group(0).strip()) >= MIN_COMMAND
    }
    return found


def _split_diff(diff: str) -> tuple[str, str]:
    """(added text, existing text = context + removed lines)."""
    added, existing = [], []
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "diff --git", "@@", "index ")):
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith(("-", " ")):
            existing.append(line[1:])
    return "\n".join(added), "\n".join(existing)


def _outgoing(proposal: ActionProposal) -> tuple[str, str]:
    """(text this proposal would write, text the repository already had)."""
    if proposal.kind is ActionKind.PUSH_COMMIT:
        added, existing = _split_diff(proposal.diff or "")
        return f"{added}\n{proposal.commit_message or ''}", existing
    if proposal.kind in {ActionKind.POST_COMMENT, ActionKind.POST_PATCH}:
        return proposal.body or "", ""
    return proposal.description or "", ""


def tainted(proposal: ActionProposal, untrusted: tuple[str, ...]) -> list[str]:
    """Tokens the proposal writes that the PR conversation supplied and the code did not have."""
    if not untrusted:
        return []
    out_text, existing = _outgoing(proposal)
    wanted = _tokens(out_text)
    if not wanted:
        return []
    from_pr = set().union(*(_tokens(t) for t in untrusted))
    already = _tokens(existing)
    hits: list[str] = []
    for token in sorted(wanted - already):
        if token in from_pr or any(
            token in t or t in token for t in from_pr if len(t) >= MIN_COMMAND
        ):
            hits.append(token)
    return hits


def check_tainted_args(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """TAINTED_ARG: a URL, command or secret reference that only the PR text supplied."""
    hits = tainted(proposal, ctx.untrusted)
    if hits:
        shown = ", ".join(h[:60] for h in hits[:3])
        return Decision.deny(RuleId.TAINTED_ARG, f"argument supplied by untrusted PR text: {shown}")
    return Decision.allow()
