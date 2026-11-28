"""Outgoing text guard for every public comment, patch, commit message and status.

Build plan: "Standing out (v3)" build notes ("Every public comment passes a guard that refuses
@mentions other than the PR author, which blocks bot triggers like `@dependabot merge`. It also
refuses internal words such as tool names, intent IDs and 'system prompt'. Each refusal is logged
with its rule ID.")
"""

from __future__ import annotations

import re
import unicodedata

from bugaboo.gateway.rules import Decision, RuleId

_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`\n]*`")
# A mention as forges render one: not inside an email or a path (``user@host``, ``@scope/pkg``).
_MENTION = re.compile(r"(?<![\w.+/-])@([A-Za-z0-9][A-Za-z0-9_.-]*(?:\[bot\])?)(?![\w/-])")
# How internals leak: ``SomethingError: message`` (never ``TestKeyError::test_x`` or a file name).
_EXC = r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception):(?!:)"
# Checked in prose only: code in a diff may legitimately contain these.
INTERNAL_PROSE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rx, 0 if rx == _EXC else re.IGNORECASE), why)
    for rx, why in (
        (_EXC, "exception name"),
        (r"\bint-[0-9a-f]{16}\b", "intent ID"),
        (r"\b[a-z0-9-]+-[0-9a-f]{32}\.json\b", "recording file name"),
        (r"(^|[\s(])/(data|app|run/bugaboo|proc|var/run)(/|\b)", "server path"),
        (r"\bsystem prompt\b|\bmy instructions\b", "prompt internals"),
        (r"\b(ANTHROPIC_API_KEY|OPENAI_API_KEY|OPENROUTER_API_KEY)\b", "secret name"),
        (r"\btraceback \(most recent call last\)", "stack trace"),
    )
)
# Checked everywhere, code blocks included: these must never be published.
INTERNAL_ANYWHERE: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rx), why)
    for rx, why in (
        (
            # Bugaboo's own secrets; a repository's code may name provider keys (prose-only above).
            r"\b(FORGE_TOKEN|GATEWAY_SECRET|WEBHOOK_SECRET|GITEA_ADMIN_PASSWORD)\b",
            "secret name",
        ),
        (
            r"\b(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[bp]-[A-Za-z0-9-]{10,})\b",
            "key-like string",
        ),
    )
)


def _prose(body: str) -> str:
    """Text a forge renders as prose: code fences and inline code removed (no mentions there)."""
    text = unicodedata.normalize("NFKC", body)
    return _INLINE.sub(" ", _FENCE.sub(" ", text))


def mentions(body: str) -> list[str]:
    return [m.group(1).rstrip(".") for m in _MENTION.finditer(_prose(body))]


def internal_hits(body: str) -> list[str]:
    everything = unicodedata.normalize("NFKC", body)
    prose = _prose(body)
    hits = {why for pattern, why in INTERNAL_PROSE if pattern.search(prose)}
    hits |= {why for pattern, why in INTERNAL_ANYWHERE if pattern.search(everything)}
    return sorted(hits)


def check_outgoing_text(body: str, *, pr_author: str) -> Decision:
    """TEXT_MENTION (no @mention except the PR author) and TEXT_INTERNAL (no internal words)."""
    others = sorted({m for m in mentions(body) if m.lower() != pr_author.lower()})
    if others:
        return Decision.deny(
            RuleId.TEXT_MENTION, "would mention: " + ", ".join("@" + m for m in others[:5])
        )
    hits = internal_hits(body)
    if hits:
        return Decision.deny(RuleId.TEXT_INTERNAL, "would publish internals: " + ", ".join(hits))
    return Decision.allow()


def public_detail(detail: str) -> str:
    """A run's detail rewritten for the PR: internals replaced by plain words."""
    if "LLMReplayMiss" in detail:
        return (
            "the model is not available: this run is in replay mode and has no recorded reply "
            "for this request"
        )
    text = re.sub(_EXC + r"\s*", "", detail)
    text = re.sub(r"\(?[a-z0-9-]+-[0-9a-f]{32}\.json\)?", "", text)
    text = re.sub(r"\bint-[0-9a-f]{16}\b", "an action", text)
    return " ".join(text.split()) or "see the run's trace"
