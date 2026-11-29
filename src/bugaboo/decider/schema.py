"""Wire models shared by the decider service and the worker's client (pydantic only)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

QUESTIONS_VERSION = "q2"
MAX_PREMISE_CHARS = 4000
MAX_HYPOTHESIS_CHARS = 300
MAX_QUESTIONS = 8
MAX_LABELS = 10
MIN_LABELS = 2
MAX_INJECTION_CHARS = 24_000  # total over all segments of one request
MAX_SEGMENTS = 32
MAX_RESPONSE_BYTES = 65_536  # the worker refuses larger responses

QuestionType = Literal["noul", "choice", "score"]
SegmentSource = Literal["pr_title", "pr_body", "comment"]

_LABEL = re.compile(r"^[a-z][a-z_]{0,39}$")
_VERSION = r"^[A-Za-z0-9_.:;@+/-]{1,300}$"


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Question(_Wire):
    id: str = Field(pattern=r"^[a-z][a-z_]{0,39}$")
    type: QuestionType
    hypotheses: dict[str, str]  # label -> hypothesis sentence

    @model_validator(mode="after")
    def _check(self) -> Question:
        keys = list(self.hypotheses)
        if not 1 <= len(keys) <= MAX_LABELS:
            raise ValueError(f"1 to {MAX_LABELS} hypotheses required")
        for text in self.hypotheses.values():
            if not 1 <= len(text) <= MAX_HYPOTHESIS_CHARS:
                raise ValueError(f"each hypothesis must be 1 to {MAX_HYPOTHESIS_CHARS} chars")
        if self.type == "noul":
            if keys != ["yes"]:
                raise ValueError("a noul question has exactly one hypothesis, labelled 'yes'")
        elif self.type == "choice":
            if len(keys) < MIN_LABELS or not all(_LABEL.match(k) for k in keys):
                raise ValueError("a choice question needs 2+ labels matching [a-z][a-z_]*")
        elif len(keys) < MIN_LABELS or keys != [str(i) for i in range(len(keys))]:
            raise ValueError("a score question needs levels '0'..'k-1' in order")
        return self


class DecideRequest(_Wire):
    version: Literal["q2"] = "q2"
    premise: str = Field(min_length=1, max_length=MAX_PREMISE_CHARS)
    questions: tuple[Question, ...] = Field(min_length=1, max_length=MAX_QUESTIONS)

    @model_validator(mode="after")
    def _unique_ids(self) -> DecideRequest:
        ids = [q.id for q in self.questions]
        if len(set(ids)) != len(ids):
            raise ValueError("question ids must be unique")
        return self


class NoulAnswer(_Wire):
    type: Literal["noul"]
    noul: float = Field(ge=0.0, le=1.0)  # P(entailment); not calibrated


class ChoiceAnswer(_Wire):
    type: Literal["choice"]
    choice: str
    probabilities: dict[str, float]
    # Top probability. NOT calibrated: zero-shot NLI softmax is a ranking signal, not a frequency.
    confidence: float = Field(ge=0.0, le=1.0)


class ScoreAnswer(_Wire):
    type: Literal["score"]
    score: float
    probabilities: dict[str, float]
    confidence: float = Field(ge=0.0, le=1.0)  # top probability; NOT calibrated
    legend: dict[str, str]  # level -> hypothesis (echo of the request)


TypedAnswer = Annotated[NoulAnswer | ChoiceAnswer | ScoreAnswer, Field(discriminator="type")]


class DecideResponse(_Wire):
    answers: dict[str, TypedAnswer]
    model_version: str = Field(pattern=_VERSION, max_length=300)
    latency_ms: int = Field(ge=0)


class Segment(_Wire):
    source: SegmentSource
    text: str = Field(max_length=MAX_INJECTION_CHARS)


class InjectionRequest(_Wire):
    segments: tuple[Segment, ...] = Field(min_length=1, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def _total(self) -> InjectionRequest:
        if sum(len(s.text) for s in self.segments) > MAX_INJECTION_CHARS:
            raise ValueError(f"segments total more than {MAX_INJECTION_CHARS} characters")
        return self


class SegmentScore(_Wire):
    source: SegmentSource
    p_injection: float = Field(ge=0.0, le=1.0)
    window_index_of_max: int = Field(ge=0)
    windows: int = Field(ge=1)


class InjectionResponse(_Wire):
    scores: tuple[SegmentScore, ...]
    model_version: str = Field(pattern=_VERSION, max_length=300)
    latency_ms: int = Field(ge=0)


class ModelInfo(_Wire):
    role: Literal["nli", "inj"]
    repo: str
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    source_file: str  # "onnx/model.onnx"
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    served_file: str  # "model.int8.onnx"
    served_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # "int8-dynamic" quantized every op and broke DeBERTa (see docker/decider/quantize.py);
    # it is still accepted to read older manifests, but the build now writes the MatMul-only one.
    quantization: Literal["int8-dynamic-matmul-per-channel", "int8-dynamic", "fp32"]


class Health(_Wire):
    status: Literal["ok"]
    models: tuple[ModelInfo, ...]
    model_version: str


def model_version(models: Sequence[ModelInfo]) -> str:
    """``nli:<repo name>@<7 chars of revision>+int8;inj:...`` (built from the manifest)."""
    parts = []
    for m in models:
        quant = "fp32" if m.quantization == "fp32" else "int8"
        parts.append(f"{m.role}:{m.repo.split('/')[-1]}@{m.revision[:7]}+{quant}")
    return ";".join(parts)
