"""The backend interface, kept apart from ``backend.py`` so importing it never loads numpy or
ONNX Runtime (unit tests use a fake backend)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from bugaboo.decider.schema import ModelInfo


class Backend(Protocol):
    nli_labels: Mapping[str, str]  # id2label from the nli config.json
    inj_labels: Mapping[str, str]
    models: tuple[ModelInfo, ...]

    def nli_logits(self, pairs: Sequence[tuple[str, str]]) -> list[list[float]]: ...

    def inj_frame_ids(self, frame: str) -> list[int]:
        """Token ids of a fixed frame that is prepended to every injection window."""
        ...

    def inj_token_ids(self, text: str) -> list[int]:
        """Token ids without special tokens."""
        ...

    def inj_logits(self, windows: Sequence[Sequence[int]]) -> list[list[float]]: ...
