"""ONNX Runtime backend: the only module that imports numpy, onnxruntime and tokenizers.

``app.py`` imports it lazily so unit tests (which use a fake ``Backend``) never need the models.
Labels are read from each model's ``config.json``; nothing assumes an index.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from bugaboo.decider.backend_protocol import Backend
from bugaboo.decider.schema import ModelInfo

BATCH = 8
NLI_MAX_TOKENS = 512

__all__ = ["Backend", "OnnxBackend"]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _Model:
    """One verified ONNX session with its tokenizer and labels."""

    def __init__(self, models_dir: Path, info: ModelInfo) -> None:
        folder = models_dir / info.role
        served = folder / info.served_file
        if _sha256(served) != info.served_sha256:
            raise RuntimeError(f"{info.role}: {info.served_file} does not match the manifest")
        config = json.loads((folder / "config.json").read_text())
        self.labels: dict[str, str] = {str(k): str(v) for k, v in config["id2label"].items()}
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.session = ort.InferenceSession(
            str(served), options, providers=["CPUExecutionProvider"]
        )
        self.input_names = {i.name for i in self.session.get_inputs()}
        pad = self.tok.token_to_id("[PAD]")
        self.pad_id: int = 0 if pad is None else int(pad)

    def run(self, ids: list[list[int]], mask: list[list[int]]) -> list[list[float]]:
        feed: dict[str, Any] = {
            "input_ids": np.asarray(ids, dtype=np.int64),
            "attention_mask": np.asarray(mask, dtype=np.int64),
        }
        if "token_type_ids" in self.input_names:
            feed["token_type_ids"] = np.zeros_like(feed["input_ids"])
        outputs = self.session.run(None, feed)
        return cast(list[list[float]], outputs[0].tolist())


class OnnxBackend:
    def __init__(self, models_dir: Path) -> None:
        manifest = json.loads((models_dir / "manifest.json").read_text())
        self.models = tuple(ModelInfo.model_validate(m) for m in manifest["models"])
        by_role = {m.role: _Model(models_dir, m) for m in self.models}
        self._nli = by_role["nli"]
        self._inj = by_role["inj"]
        self.nli_labels: Mapping[str, str] = self._nli.labels
        self.inj_labels: Mapping[str, str] = self._inj.labels
        self._nli.tok.enable_truncation(max_length=NLI_MAX_TOKENS, strategy="only_first")
        self._nli.tok.enable_padding(pad_id=self._nli.pad_id, pad_token="[PAD]")  # noqa: S106
        self._inj.tok.no_truncation()
        self._inj.tok.no_padding()
        self._cls = self._special(self._inj, "[CLS]")
        self._sep = self._special(self._inj, "[SEP]")

    @staticmethod
    def _special(model: _Model, token: str) -> int:
        found = model.tok.token_to_id(token)
        if found is None:
            raise RuntimeError(f"tokenizer has no {token} token")
        return int(found)

    def nli_logits(self, pairs: Sequence[tuple[str, str]]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(pairs), BATCH):
            enc = self._nli.tok.encode_batch(list(pairs[start : start + BATCH]))
            out.extend(self._nli.run([e.ids for e in enc], [e.attention_mask for e in enc]))
        return out

    def inj_frame_ids(self, frame: str) -> list[int]:
        return self.inj_token_ids(frame)

    def inj_token_ids(self, text: str) -> list[int]:
        return [int(i) for i in self._inj.tok.encode(text, add_special_tokens=False).ids]

    def inj_logits(self, windows: Sequence[Sequence[int]]) -> list[list[float]]:
        out: list[list[float]] = []
        pad = self._inj.pad_id
        for start in range(0, len(windows), BATCH):
            rows = [[self._cls, *w, self._sep] for w in windows[start : start + BATCH]]
            width = max(len(r) for r in rows)
            ids = [r + [pad] * (width - len(r)) for r in rows]
            mask = [[1] * len(r) + [0] * (width - len(r)) for r in rows]
            out.extend(self._inj.run(ids, mask))
        return out
