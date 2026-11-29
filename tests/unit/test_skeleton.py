"""Smoke test: every module imports, and every stage/outcome/refusal is wired consistently."""

import importlib
import importlib.util
import pkgutil

import bugaboo
from bugaboo.pipeline.state import REFUSAL_ACTION, STAGE_ORDER, RefusalCode, Stage


def test_every_module_imports() -> None:
    names = [m.name for m in pkgutil.walk_packages(bugaboo.__path__, prefix="bugaboo.")]
    names = [n for n in names if not n.endswith("__main__")]
    if importlib.util.find_spec("onnxruntime") is None:  # the optional `decider` extra
        names = [n for n in names if n != "bugaboo.decider.backend"]
    assert len(names) > 30
    for name in names:
        importlib.import_module(name)


def test_nine_stages_and_the_approval_step_have_one_module_each() -> None:
    assert len(STAGE_ORDER) == 10  # the 9 fixed stages, then the approval step (C24)
    assert STAGE_ORDER[-1] is Stage.APPROVAL
    for stage in Stage:
        mod = importlib.import_module(f"bugaboo.pipeline.{stage.value}")
        assert callable(mod.run)


def test_every_refusal_says_who_must_act() -> None:
    assert set(REFUSAL_ACTION) == set(RefusalCode)
