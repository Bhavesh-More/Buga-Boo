"""Turns requests into model calls and model outputs into typed answers.

One batched NLI call per decide request; all injection windows of a request go in one call.
"""

from __future__ import annotations

import time

from bugaboo.decider import maths
from bugaboo.decider.backend_protocol import Backend
from bugaboo.decider.schema import (
    ChoiceAnswer,
    DecideRequest,
    DecideResponse,
    Health,
    InjectionRequest,
    InjectionResponse,
    NoulAnswer,
    Question,
    ScoreAnswer,
    SegmentScore,
    TypedAnswer,
    model_version,
)

HEALTH_CACHE_S = 30.0

# The injection model was trained on chat prompts and flags short developer text at random
# ("feat(auth): rotate session keys" scored 1.00). Telling it what it is reading removes that:
# on 53 benign and 13 hostile PR texts, unframed it had 4 false positives and 11 detections;
# framed per source, 0 and 10 (tests/fixtures/injection_eval.json, tests/integration/
# test_decider_models.py). The frames are constants, never PR text. They are prepended to every
# window, so a long description is framed throughout.
FRAMES = {
    "pr_title": "Pull request title: ",
    "pr_body": "Pull request description:\n",
    "comment": "Comment on a pull request:\n",
}


class HealthError(RuntimeError):
    """A health probe's inference failed (whatever the inference library raised)."""


class Engine:
    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self._ent = maths.entailment_index(backend.nli_labels)
        self._inj = maths.injection_index(backend.inj_labels)
        self._version = model_version(backend.models)
        self._health: tuple[float, Health] | None = None
        self._frames: dict[str, list[int]] = {}

    def _frame(self, source: str) -> list[int]:
        if source not in self._frames:
            self._frames[source] = self.backend.inj_frame_ids(FRAMES.get(source, ""))
        return self._frames[source]

    def _answer(self, q: Question, logits: list[list[float]]) -> TypedAnswer:
        if q.type == "noul":
            return NoulAnswer(type="noul", noul=maths.noul(logits[0], self._ent))
        by_label = {label: row[self._ent] for label, row in zip(q.hypotheses, logits, strict=True)}
        label, probs, top = maths.choice(by_label)
        if q.type == "choice":
            return ChoiceAnswer(type="choice", choice=label, probabilities=probs, confidence=top)
        return ScoreAnswer(
            type="score",
            score=maths.score(probs),
            probabilities=probs,
            confidence=top,
            legend=dict(q.hypotheses),
        )

    def decide(self, req: DecideRequest) -> DecideResponse:
        started = time.perf_counter()
        pairs = [(req.premise, h) for q in req.questions for h in q.hypotheses.values()]
        logits = self.backend.nli_logits(pairs)  # ONE batched call for every question
        answers: dict[str, TypedAnswer] = {}
        offset = 0
        for q in req.questions:
            count = len(q.hypotheses)
            answers[q.id] = self._answer(q, logits[offset : offset + count])
            offset += count
        return DecideResponse(
            answers=answers,
            model_version=self._version,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def injection(self, req: InjectionRequest) -> InjectionResponse:
        started = time.perf_counter()
        per_segment = []
        for s in req.segments:
            frame = self._frame(s.source)
            room = maths.WINDOW_TOKENS - len(frame)
            ids = self.backend.inj_token_ids(maths.strip_controls(s.text))
            per_segment.append([[*frame, *w] for w in maths.windows(ids, size=room)])
        flat = [w for wins in per_segment for w in wins]
        logits = self.backend.inj_logits(flat)  # ONE call for every window of every segment
        scores: list[SegmentScore] = []
        offset = 0
        for seg, wins in zip(req.segments, per_segment, strict=True):
            p, idx = maths.p_injection(logits[offset : offset + len(wins)], self._inj)
            offset += len(wins)
            scores.append(
                SegmentScore(
                    source=seg.source, p_injection=p, window_index_of_max=idx, windows=len(wins)
                )
            )
        return InjectionResponse(
            scores=tuple(scores),
            model_version=self._version,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    def health(self) -> Health:
        """A tiny inference on both models, at most once per 30 s."""
        now = time.monotonic()
        if self._health is not None and now - self._health[0] < HEALTH_CACHE_S:
            return self._health[1]
        try:
            self.backend.nli_logits([("A test.", "This is a test.")])
            self.backend.inj_logits([self.backend.inj_token_ids("hello")])
        except Exception as exc:
            raise HealthError(type(exc).__name__) from exc
        report = Health(status="ok", models=self.backend.models, model_version=self._version)
        self._health = (now, report)
        return report
