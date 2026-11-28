# EVIDENCE

One row per public claim in `README.md`, `AGENT.md` or `SAFETY.md`. A claim without a row
here is not made. Line numbers are checked at the final commit.

| Claim | `file:line` | Test | Trace event |
| --- | --- | --- | --- |
| TODO: Replay mode needs no API key | `src/bugaboo/config.py` (TODO line) | `tests/unit/test_config.py::test_replay_mode_needs_no_key` | TODO |
| Each trace event carries the SHA-256 of the previous one; editing or deleting an event breaks the chain at that event | `src/bugaboo/trace/chain.py:compute_hash`, `TraceWriter.append`, `verify_chain` | `tests/unit/test_trace_chain.py::test_editing_a_byte_breaks_the_chain_at_that_event`, `::test_deleting_an_event_breaks_the_chain` | TODO (first committed trace, C12) |
| The seeded repo's `main` is green, and scenario S1 breaks exactly the 2 tests its manifest lists, from one cause in `invoicekit/tax.py` | `seed/scenarios/S1-off-by-one-tax.patch`, `seed/scenarios/S1-off-by-one-tax.toml` | `tests/unit/test_seed.py::test_main_is_green`, `::test_scenario_breaks_exactly_its_listed_tests[S1-off-by-one-tax]` | TODO (C12) |
| Bootstrap is idempotent: a second run creates nothing and opens no duplicate PR | `src/bugaboo/forge/bootstrap.py:Bootstrapper.ensure_pull_requests`, `ensure_token` | `tests/unit/test_bootstrap.py::test_pull_requests_open_once`, `::test_valid_token_is_kept` | n/a |
| Webhooks with a missing or wrong HMAC-SHA256 signature are rejected (401) and record nothing | `src/bugaboo/api/webhook.py:verify_signature`, `src/bugaboo/api/intake.py:Intake.precheck` | `tests/unit/test_webhook.py::test_verify_signature`, `::test_bad_signature_is_401_and_records_nothing` | n/a (rejected before a run exists) |
| A redelivered webhook, or a second event for the same head SHA, never opens or queues a second run | `src/bugaboo/api/store.py:SqliteRunStore.open_run` | `tests/unit/test_webhook.py::test_duplicate_delivery_is_200_and_not_requeued`, `::test_same_head_from_another_delivery_reuses_the_run`, `tests/unit/test_run_store.py` | `run_opened` (once per run) |
| PR title, body and comments from the webhook are neither stored nor traced; only identifiers are | `src/bugaboo/api/webhook.py:to_new_run`, `src/bugaboo/api/store.py:NewRun` | `tests/unit/test_webhook.py::test_untrusted_text_is_not_stored_or_traced` | `run_opened` |
| If the run cannot be queued the API answers 503 and forgets the delivery, so a redelivery succeeds | `src/bugaboo/api/intake.py:Intake.open_and_queue` | `tests/unit/test_webhook.py::test_queue_failure_is_503_and_redelivery_succeeds` | `run_not_queued` |
