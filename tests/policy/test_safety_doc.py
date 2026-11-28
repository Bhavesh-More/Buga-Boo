"""SAFETY.md must list every rule ID the code defines, so docs cannot drift from code."""

from pathlib import Path

import pytest

from bugaboo.gateway.rules import RuleId

SAFETY = Path(__file__).resolve().parents[2] / "SAFETY.md"


@pytest.mark.policy
@pytest.mark.parametrize("rule", list(RuleId))
def test_rule_has_safety_row(rule: RuleId) -> None:
    rows = [
        line for line in SAFETY.read_text(encoding="utf-8").splitlines() if line.startswith("|")
    ]
    assert any(f"`{rule.value}`" in row for row in rows), f"{rule.value} missing from SAFETY.md"
