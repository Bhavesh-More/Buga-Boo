import pytest

from bugaboo.pipeline.diffstat import DiffError, parse_diff

S1 = """diff --git a/invoicekit/tax.py b/invoicekit/tax.py
index 831668c..cfd7829 100644
--- a/invoicekit/tax.py
+++ b/invoicekit/tax.py
@@ -19,8 +19,12 @@
-    return (numerator + denominator // 2) // denominator
+    return (numerator + (denominator - 1) // 2) // denominator
+    # comment
"""


def test_counts_files_and_lines() -> None:
    stat = parse_diff(S1)
    assert stat.files == ("invoicekit/tax.py",)
    assert (stat.lines_added, stat.lines_removed) == (2, 1)
    assert stat.binary_files == ()


def test_binary_files_are_listed() -> None:
    diff = S1 + "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n"
    assert parse_diff(diff).binary_files == ("logo.png",)


@pytest.mark.parametrize("bad", ["", "not a diff\n", S1.rstrip("\n")])
def test_empty_foreign_or_truncated_diffs_are_rejected(bad: str) -> None:
    with pytest.raises(DiffError):
        parse_diff(bad)
