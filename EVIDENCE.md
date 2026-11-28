# EVIDENCE

One row per public claim in `README.md`, `AGENT.md` or `SAFETY.md`. A claim without a row
here is not made. Line numbers are checked at the final commit.

| Claim | `file:line` | Test | Trace event |
| --- | --- | --- | --- |
| TODO: Replay mode needs no API key | `src/bugaboo/config.py` (TODO line) | `tests/unit/test_config.py::test_replay_mode_needs_no_key` | TODO |
| Each trace event carries the SHA-256 of the previous one; editing or deleting an event breaks the chain at that event | `src/bugaboo/trace/chain.py:compute_hash`, `TraceWriter.append`, `verify_chain` | `tests/unit/test_trace_chain.py::test_editing_a_byte_breaks_the_chain_at_that_event`, `::test_deleting_an_event_breaks_the_chain` | TODO (first committed trace, C12) |
