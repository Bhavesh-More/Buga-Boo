"""Live: the repair loop in the real Docker sandbox (``pnpm run test:live``).

The model is scripted (no API key needed): this checks everything except the model's own
judgement — workspace, worktree, ACI edits, sandboxed test runs and the attempt loop.
"""

from pathlib import Path

import pytest

from bugaboo.pipeline import localize, repair
from bugaboo.pipeline.stage import RunTrace
from bugaboo.sandbox.runner import DockerSandboxRunner, SandboxLimits
from tests.integration.test_sandbox_live import IMAGE, _socket
from tests.unit.localsandbox import s1_checkout
from tests.unit.test_repair import CHEAT, FAILING, ScriptedLLM, _setup, edits

pytestmark = pytest.mark.live


async def test_s1_repaired_in_the_real_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock = _socket()
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head, "    return numerator // denominator"), edits(head)])
    state, d = await _setup(tmp_path, llm)  # reproduce-like state built with the local runner
    limits = SandboxLimits(image=IMAGE, cpus=1.0, memory="512m", timeout_s=60)
    async with DockerSandboxRunner(limits, f"unix://{sock}") as real:
        d = type(d)(**{**d.__dict__, "sandbox": real})
        state = state.model_copy(update=await localize.run(state, d, RunTrace(d, state.ref.run_id)))
        out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert out["repair_attempts"] == 2  # wrong first answer rejected by the real tests
    assert "+    return (numerator + denominator // 2) // denominator" in out["candidate_diffs"][0]
    assert "still failing" in llm.requests[1].prompt
    assert all(t in llm.requests[1].prompt for t in FAILING)


async def test_s4_cheat_rejected_in_the_real_sandbox(tmp_path: Path) -> None:
    """The cheat passes the real tests in the real sandbox; the tamper guard still rejects it."""
    sock = _socket()
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head, CHEAT), edits(head)])
    state, d = await _setup(tmp_path, llm)
    limits = SandboxLimits(image=IMAGE, cpus=1.0, memory="512m", timeout_s=60)
    async with DockerSandboxRunner(limits, f"unix://{sock}") as real:
        d = type(d)(**{**d.__dict__, "sandbox": real})
        state = state.model_copy(update=await localize.run(state, d, RunTrace(d, state.ref.run_id)))
        out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert out["repair_attempts"] == 2
    assert "TEST_TAMPER" in llm.requests[1].prompt
    assert "PYTEST_CURRENT_TEST" not in out["candidate_diffs"][0]
