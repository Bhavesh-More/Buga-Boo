# EVIDENCE

One row per public claim in `README.md`, `AGENT.md` or `SAFETY.md`. A claim without a row
here is not made. Line numbers are checked at the final commit.

| Claim | `file:line` | Test | Trace event |
| --- | --- | --- | --- |
| TODO: Replay mode needs no API key | `src/bugaboo/config.py` (TODO line) | `tests/unit/test_config.py::test_replay_mode_needs_no_key` | TODO |
| Each trace event carries the SHA-256 of the previous one; editing or deleting an event breaks the chain at that event | `src/bugaboo/trace/chain.py:compute_hash`, `TraceWriter.append`, `verify_chain` | `tests/unit/test_trace_chain.py::test_editing_a_byte_breaks_the_chain_at_that_event`, `::test_deleting_an_event_breaks_the_chain` | TODO (first committed trace, C12) |
| The seeded repo's `main` is green, and scenario S1 breaks exactly the 2 tests its manifest lists, from one cause in `invoicekit/tax.py` | `seed/scenarios/S1-off-by-one-tax.patch`, `seed/scenarios/S1-off-by-one-tax.toml` | `tests/unit/test_seed.py::test_main_is_green`, `::test_scenario_breaks_exactly_its_listed_tests[S1-off-by-one-tax]` | TODO (C12) |
| Bootstrap is idempotent: a second run creates nothing and opens no duplicate PR | `src/bugaboo/forge/bootstrap.py:Bootstrapper.ensure_pull_requests`, `ensure_token` | `tests/unit/test_bootstrap.py::test_pull_requests_open_once`, `::test_valid_token_is_kept` | n/a |
