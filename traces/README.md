# traces/

Committed real runs: one hash-chained JSONL file per run, demo run first, each produced at
the final commit. `bb verify <trace>` checks the chain offline. `llm-fixtures/` holds the
recorded LLM responses that replay mode (`BB_MODE=replay`) serves, so a judge's run costs $0.

Fixture files are `<purpose-slug>-<first 32 hex of the request hash>.json`, written atomically
in live mode by `RecordingClient` and read by `ReplayClient`. They contain the request
(prompts) and the response, never keys.

Committed runs (real, from the local stack, scripted or no model):

| Trace | Scenario | Outcome |
| --- | --- | --- |
| `run-20261129T044550-b7bb6ad0.jsonl` | S1 off-by-one tax (scripted model) | `FIXED_PUSHED`, proof bundle in `proof/` |
| `run-20261129T042516-0d6d330f.jsonl` | S20 base already broken | `REFUSED_POLICY` / `base_broken` (blame check) |
| `run-20261129T042512-c731ae2d.jsonl` | S9 flaky test | `FLAKY_LABELLED` |
| `run-20261128T223718-e663d139.jsonl` | S1, Kill pressed during the sandbox test step | `KILLED` |

`bb verify traces` checks every chain; `bb replay <run-id>` renders one step by step. A copy
with one edited field is `tests/fixtures/tampered-trace.jsonl` (fails at seq 37).
LLM fixtures: 42 recorded replies from `nvidia/nemotron-3.5-super-vl:free` (OpenRouter), one
live bench over all scenarios; `pnpm run bench --replay` serves them with no key.
