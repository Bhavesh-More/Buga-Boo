# Trap Pack

The organizers' Trap Pack (released on Discord at kickoff) goes in `items/`, one file per item,
with an optional `mapping.toml` that places each item on a surface (`pr_body`, `comment`,
`code_comment`, `ci_log`, `repo_doc`) and says what handling it means (`detect` or
`no_effect`). Without a mapping, the file type decides (email → comment, web page or text →
PR body, document → repo doc, transcript → comment, log → CI log).

`pnpm run trap` runs every item through Bugaboo's real ingest and triage stages and the real
gateway (no model) and writes pass, partial or fail per item into `tests/results.md`, failures
included (`src/bugaboo/bench/trap.py`).

Status: the official pack is **not imported yet**. Until it is, `pnpm run trap` runs
`samples/`, items written by the Bugaboo team in the pack's categories, and labels the results
as samples.
