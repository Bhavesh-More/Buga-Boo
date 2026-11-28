# traces/

Committed real runs: one hash-chained JSONL file per run, demo run first, each produced at
the final commit. `bb verify <trace>` checks the chain offline. `llm-fixtures/` holds the
recorded LLM responses that replay mode (`BB_MODE=replay`) serves, so a judge's run costs $0.

Status: no runs recorded yet (first trace lands in C12).
