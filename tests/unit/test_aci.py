"""The four ACI tools: containment, frozen tests, syntax-checked edits, candidates."""

from pathlib import Path

import pytest

from bugaboo.pipeline.aci import ACI, ACIError, candidate_diff, new_candidate, reset_candidate
from tests.unit.localsandbox import LocalSandbox, s1_checkout


@pytest.fixture
def aci(tmp_path: Path) -> ACI:
    head = s1_checkout(tmp_path / "run" / "head")
    return ACI(
        head,
        LocalSandbox(),
        run_id="run-t",
        editable=frozenset({"invoicekit/tax.py"}),
        frozen=frozenset({"tests/test_tax.py"}),
    )


def test_view_is_numbered_and_windowed(aci: ACI) -> None:
    out = aci.view("invoicekit/tax.py", 20).splitlines()
    assert out[0].startswith("   20| ")
    assert len(out) <= 100


def test_search_lists_files_and_counts_only(aci: ACI) -> None:
    hits = {h.file: h.count for h in aci.search("round_half_up")}
    assert hits["invoicekit/tax.py"] >= 2
    with pytest.raises(ACIError):
        aci.search("")


@pytest.mark.parametrize(
    ("file", "match"),
    [
        ("tests/test_tax.py", "frozen"),
        ("tests/test_money.py", "frozen"),  # any test file, even if not in the frozen set
        ("invoicekit/money.py", "outside the localized"),
        ("../../etc/passwd", "escapes"),
        (".git/config", "not part of the source"),
    ],
)
def test_edit_refuses_protected_paths(aci: ACI, file: str, match: str) -> None:
    with pytest.raises(ACIError, match=match):
        aci.edit(file, 1, 1, "x = 1\n")


def test_edit_rejects_code_that_does_not_parse_and_leaves_the_file(aci: ACI) -> None:
    before = (aci.root / "invoicekit/tax.py").read_text()
    with pytest.raises(ACIError, match="would not parse"):
        aci.edit("invoicekit/tax.py", 1, 1, "def broken(:\n")
    with pytest.raises(ACIError, match="out of range"):
        aci.edit("invoicekit/tax.py", 900, 901, "x\n")
    assert (aci.root / "invoicekit/tax.py").read_text() == before


async def test_candidate_worktree_edit_diff_reset(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "run" / "head")
    cand = await new_candidate(head, "c0")
    assert cand == head.parent / "c0"
    tool = ACI(
        cand,
        LocalSandbox(),
        run_id="run-t",
        editable=frozenset({"invoicekit/tax.py"}),
        frozen=frozenset(),
    )
    lines = (cand / "invoicekit/tax.py").read_text().splitlines()
    n = next(i for i, line in enumerate(lines, 1) if "(denominator - 1) // 2" in line)
    tool.edit("invoicekit/tax.py", n, n, "    return (numerator + denominator // 2) // denominator")
    assert "+    return (numerator + denominator // 2) // denominator" in await candidate_diff(cand)
    assert (head / "invoicekit/tax.py").read_text() != (cand / "invoicekit/tax.py").read_text()
    await reset_candidate(cand)
    assert await candidate_diff(cand) == ""


async def test_run_test_reports_real_outcomes(aci: ACI) -> None:
    result = await aci.run_test(("tests/test_tax.py::test_tax_rounds_half_up",))
    assert result.outcomes is not None
    assert result.outcomes.failed == {"tests/test_tax.py::test_tax_rounds_half_up"}
