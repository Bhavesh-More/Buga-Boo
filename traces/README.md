# traces/

Committed real runs: one hash-chained JSONL file per run, demo run first, each produced at
the final commit. `bb verify <trace>` checks the chain offline. `llm-fixtures/` holds the
recorded LLM responses that replay mode (`BB_MODE=replay`) serves, so a judge's run costs $0.

Fixture files are `<purpose-slug>-<first 32 hex of the request hash>.json`, written atomically
in live mode by `RecordingClient` and read by `ReplayClient`. They contain the request
(prompts) and the response, never keys.

Status: no runs or fixtures recorded yet (first trace lands in C12).
