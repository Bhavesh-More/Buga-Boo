"""Pure-Python maths for the decider: softmax, label lookup, chunking and aggregation.

No numpy here so the rules are unit-tested without the models or ONNX Runtime.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence

WINDOW_TOKENS = 480
WINDOW_OVERLAP = 64
MAX_TOKENS = 512
_CONTROLS = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad]")


def strip_controls(text: str) -> str:
    """Remove zero-width and bidirectional control characters (they hide text from readers)."""
    return _CONTROLS.sub("", text)


def softmax(logits: Sequence[float]) -> list[float]:
    """Numerically stable softmax (the max is subtracted first); the result sums to 1."""
    top = max(logits)
    exps = [math.exp(x - top) for x in logits]
    total = sum(exps)
    return [e / total for e in exps]


def label_index(id2label: Mapping[str, str], wanted: str) -> int:
    """Index of the label named ``wanted`` (case-insensitive, exact). Raises if absent or
    duplicated: label order is read from the model's config, never assumed."""
    hits = [int(i) for i, name in id2label.items() if name.lower() == wanted.lower()]
    if len(hits) != 1:
        raise ValueError(f"label {wanted!r} found {len(hits)} times in {dict(id2label)}")
    return hits[0]


def entailment_index(id2label: Mapping[str, str]) -> int:
    return label_index(id2label, "entailment")


def injection_index(id2label: Mapping[str, str]) -> int:
    return label_index(id2label, "injection")


def noul(pair_logits: Sequence[float], ent: int) -> float:
    """P(entailment) for one (premise, hypothesis) pair."""
    return softmax(pair_logits)[ent]


def choice(entail_logits: Mapping[str, float]) -> tuple[str, dict[str, float], float]:
    """Single-label choice: softmax of the entailment logits across labels. Ties go to the
    first label in insertion order. Returns (label, probabilities, top probability)."""
    labels = list(entail_logits)
    probs = softmax([entail_logits[k] for k in labels])
    best = max(range(len(labels)), key=lambda i: (probs[i], -i))
    return labels[best], dict(zip(labels, probs, strict=True)), probs[best]


def score(probabilities: Mapping[str, float]) -> float:
    """Expected level: sum(level * p)."""
    return sum(int(level) * p for level, p in probabilities.items())


def windows(
    ids: Sequence[int], size: int = WINDOW_TOKENS, overlap: int = WINDOW_OVERLAP
) -> list[list[int]]:
    """Split token ids into windows of at most ``size`` with ``overlap`` shared ids; the last
    window ends exactly at the end. A short (or empty) input is one window."""
    n = len(ids)
    if n <= size:
        return [list(ids)]
    step = size - overlap
    starts = []
    start = 0
    while start + size < n:
        starts.append(start)
        start += step
    starts.append(n - size)
    return [list(ids[s : s + size]) for s in starts]


def p_injection(window_logits: Sequence[Sequence[float]], inj: int) -> tuple[float, int]:
    """Max over windows of P(injection), and the index of the first window reaching it."""
    probs = [softmax(w)[inj] for w in window_logits]
    best = max(range(len(probs)), key=lambda i: (probs[i], -i))
    return probs[best], best
