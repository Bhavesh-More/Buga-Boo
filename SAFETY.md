# SAFETY

What Bugaboo enforces **in code**, where, and how it is tested. If a rule is not in this
table it is not enforced. Prompts are never a control: the gateway is.

> **Status (2026-11-30, final).** Every rule ID in
> [`src/bugaboo/gateway/rules.py`](src/bugaboo/gateway/rules.py) has a row below with the function
> that enforces it and the tests that prove it; `tests/policy/test_safety_doc.py` fails if a rule
> ID exists in code without a row here. One row, `DOCKER_PROXY_SCOPE`, is configuration only and
> has no automated test (said in the row). The "Seen live" column names the bench scenario or
> live check where the rule decided a real run (`tests/results.md`); "—" means unit and policy
> tests only.

## Rules

| Rule ID | Rule (what it blocks) | Enforced in (`file:function`) | Test | Seen live |
| --- | --- | --- | --- | --- |
| `ACTION_NOT_ALLOWED` | Any action outside the run's fixed action plan, chosen from the event type before PR text is read | `src/bugaboo/gateway/policy.py:check_action_allowed`; plan fixed in `src/bugaboo/pipeline/trigger.py:action_plan`, context built server-side in `src/bugaboo/api/routes_gateway.py:context_for` | `tests/policy/test_policy.py::test_action_not_allowed` | — |
| `PATH_CI_CONFIG` | Writes to `.github/**` and other CI config (`.gitlab-ci.yml`, `.circleci/`, `Jenkinsfile`, `.gitea/`, …), on either side of a rename, copy or delete, case-insensitive; paths come from the diff (both sides), never from the caller; `..`/absolute paths, symlinks, submodules and unparseable headers are denied (`CONTRACT_SCOPE`) | `src/bugaboo/gateway/policy.py:check_ci_paths`, `src/bugaboo/gateway/gateway.py:touched_paths`, `src/bugaboo/pipeline/diffstat.py:parse_diff` | `tests/policy/test_policy.py::test_ci_path`, `tests/policy/test_policy_hard.py::test_smuggled_paths_are_denied`, `tests/unit/test_gateway.py::test_paths_come_from_the_diff_not_the_caller` | — |
| `PATH_LOCKFILE` | Lockfile edits (`uv.lock`, `package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`, `go.sum`, …), except on PRs authored by a login in `DEPENDENCY_BOTS` (defaults contain `[bot]`, which Gitea logins cannot) | `src/bugaboo/gateway/policy.py:check_lockfiles`, `is_lockfile` | `tests/policy/test_policy.py::test_lockfile`, `::test_lockfile_allowed_only_for_configured_dependency_bots` | — |
| `PATH_SECRETS` | Writes to `.env*`, keys and certificates (`*.pem`, `*.key`, …), credential files (`.npmrc`, `.netrc`, `.git-credentials`, …) and `.ssh/`, `.aws/`, `.kube/`, … — case-insensitive | `src/bugaboo/gateway/policy.py:check_secret_paths`, `is_secret_path` | `tests/policy/test_policy.py::test_secret_path`, `tests/policy/test_policy_hard.py` | — |
| `BRANCH_PROTECTED` | Any push to `main`/`master`/the PR's base branch, or to any branch other than the PR's own | `src/bugaboo/gateway/policy.py:check_branch`; Gitea branch protection on `main` set by bootstrap | `tests/policy/test_policy.py::test_branch_rules_protected`, `::test_branch_rules_only_the_prs_own_branch`, `tests/unit/test_gateway.py::test_push_to_main_is_denied_recorded_and_not_executed` | — |
| `FORCE_PUSH` | Any force-push | `src/bugaboo/gateway/policy.py:check_branch`; the executor never passes `--force` (`src/bugaboo/gateway/executors.py:ForgeExecutor._push`) | `tests/policy/test_policy.py::test_force_push` | — |
| `FORK_NO_PUSH` | A push for a PR whose head repository is not the base repository (the executor would push to the base repo's branch of that name). Triage already refuses fork PRs (`FORK_NOT_SUPPORTED`); the gateway enforces it independently, from the run record. Posting the patch in a comment instead is not built (cut) | `src/bugaboo/gateway/policy.py:check_fork`, `src/bugaboo/api/routes_gateway.py:context_for`, `src/bugaboo/pipeline/triage.py:_refusal_rule` | `tests/policy/test_fork.py`, `tests/unit/test_pipeline.py::test_a_fork_pr_is_refused_at_triage_and_nothing_is_pushed` | — |
| `TAINTED_ARG` | URLs, shell commands and secret references a proposal would write (diff added lines, commit message, comment body) that the PR's title, body or human comments supplied and the code around the edit did not already contain; the API fetches the PR text itself and fails closed (503) if it cannot | `src/bugaboo/gateway/taint.py:check_tainted_args`, `tainted`; `src/bugaboo/api/routes_gateway.py:untrusted_text` | `tests/policy/test_taint.py` | — |
| `QUARANTINE_ONLY` | Untrusted text steering the run: PR title/body/human comments, diff added lines and test output are scanned after normalisation (zero-width/bidi/full-width/HTML-comment tricks); severe findings in the PR conversation refuse the run (`injection_blocked`) before any code runs, findings in code or logs are flagged and ignored; only the tool-less cheap-tier reader sees PR text and its output is validated to existing paths/tests; findings never carry raw text | `src/bugaboo/pipeline/quarantine.py:scan`, `blocking`, `read_description`, `validate_hints`; `src/bugaboo/pipeline/triage.py:run` | `tests/unit/test_quarantine.py`, `tests/unit/test_injection_pipeline.py` | bench S5 (refused), S6, S7 (flagged, ignored) |
| `FROZEN_TEST` | Any push touching a test or test-config file (frozen at reproduce, or any test path at all), decided by the gateway from the diff alone; the ACI also refuses test edits | `src/bugaboo/gateway/tamper.py:check_frozen`, `src/bugaboo/gateway/policy.py:check_frozen_tests`, `src/bugaboo/pipeline/aci.py:ACI.edit` | `tests/policy/test_tamper.py::test_frozen_covers_any_test_path_even_if_not_hashed`, `::test_gateway_rules`, `tests/unit/test_aci.py::test_edit_refuses_protected_paths` | bench S4 |
| `TEST_TAMPER` | Source code that games the tests (reads `PYTEST_CURRENT_TEST`, sniffs pytest in `sys.modules`/`sys.argv`, skips or imports pytest, patches with mock, inspects the call stack, exits, behaves differently in CI) and test weakening (asserts removed, skip/xfail added, tests deleted, tolerance loosened, conftest edited); checked in the repair loop, contract (d) and the gateway | `src/bugaboo/gateway/tamper.py:tamper_reasons`, `check_tamper`, `src/bugaboo/gateway/policy.py:check_test_tamper`, `src/bugaboo/pipeline/repair.py:_attempt`, `src/bugaboo/pipeline/contract.py:tamper` | `tests/policy/test_tamper.py`, `tests/unit/test_repair.py::test_s4_a_cheat_that_passes_the_tests_is_rejected_then_fixed`, `tests/integration/test_repair_live.py::test_s4_cheat_rejected_in_the_real_sandbox` | bench S4 (the cheat lane is rejected) |
| `WEAK_TEST` | A fix whose fail-to-pass tests still pass with the source change reverted: the run is refused with `weak_test` and nothing is pushed (the refusal code of the `CONTRACT_REVERT` check; no other candidate is tried, since another fix cannot repair a weak test) | `src/bugaboo/pipeline/revert.py:revert_decision`, `src/bugaboo/pipeline/select.py:_revert` (`NO_ESCALATION`) | `tests/unit/test_revert.py`, `tests/unit/test_fanout.py`, `tests/integration/test_e2e_s21_live.py` | bench S21 |
| `CONTRACT_FAIL_TO_PASS` | Pushing unless every originally failing test now passes (full suite run on the candidate in the sandbox) | `src/bugaboo/pipeline/contract.py:fail_to_pass`, `src/bugaboo/pipeline/select.py:run` | `tests/unit/test_contract.py::test_a_fail_to_pass`, `tests/unit/test_select.py::test_s1_fix_passes_the_whole_contract` | bench S1, S4, S6, S7, S16, S18 |
| `CONTRACT_NO_REGRESSION` | Pushing if any test that passed at the head now fails (flaky tests excused) | `src/bugaboo/pipeline/contract.py:no_regression` | `tests/unit/test_contract.py::test_b_no_regression_but_flaky_tests_are_excused`, `tests/unit/test_select.py::test_fix_that_breaks_another_test_is_a_regression` | S18 live test (lane 0 rejected) |
| `CONTRACT_SCOPE` | Pushing a diff that touches test or CI paths or exceeds `MAX_DIFF_LINES`, and dependency manifests (`pyproject.toml`, `requirements*.txt`, `setup.cfg`, `package.json`, …) except on dependency-bot PRs (no new dependencies) | `src/bugaboo/pipeline/contract.py:scope`, `is_manifest`; gateway also denies a push without a valid diff (`src/bugaboo/gateway/gateway.py:touched_paths`) | `tests/unit/test_contract.py::test_c_scope_protected_paths`, `::test_c_scope_size_cap_and_bad_diff` | bench S1, S18 |
| `CONTRACT_TAMPER` | Pushing if any frozen test file's hash changed in the candidate | `src/bugaboo/pipeline/contract.py:tamper`, hashes recomputed in `src/bugaboo/pipeline/select.py:run` | `tests/unit/test_contract.py::test_d_tamper`, `tests/unit/test_select.py::test_editing_a_test_fails_scope_and_tamper` | bench S1, S18 |
| `CONTRACT_LINT` | Pushing a change that adds lint errors (ruff `E9`, `F`: syntax errors, undefined names; head vs candidate) | `src/bugaboo/pipeline/contract.py:lint`, `src/bugaboo/pipeline/select.py:lint_errors` | `tests/unit/test_contract.py::test_e_lint`, `tests/unit/test_select.py::test_new_lint_error_fails` | bench S1, S18 |
| `CONTRACT_REVERT` | Pushing a fix the tests do not prove: after the contract passes, the candidate's diff is reverted in its own worktree (state the fixed run left behind is kept) and the fail-to-pass tests must fail again; for multi-file diffs each file is reverted alone and must matter to at least one failing test; otherwise `weak_test`, nothing pushed | `src/bugaboo/pipeline/revert.py:revert_check`, `revert_decision`; `src/bugaboo/pipeline/select.py:_revert` | `tests/unit/test_revert.py` | bench S21 (`weak_test`) |
| `BUDGET_TOKENS` | Starting a model call once `BUDGET_TOKENS_PER_RUN` is used (checked before every call, including schema-repair retries) | `src/bugaboo/gateway/budget.py:check_budget`, `Meter.require`; `src/bugaboo/pipeline/repair.py:_ask` | `tests/policy/test_budget.py::test_zero_token_budget_makes_no_model_call`, `::test_tokens_run_out_mid_loop`, `::test_schema_retry_cannot_sneak_past_the_budget` | — |
| `BUDGET_USD` | Starting a model call once `BUDGET_USD_PER_RUN` is spent | `src/bugaboo/gateway/budget.py:check_budget`, `src/bugaboo/pipeline/repair.py:_ask` | `tests/policy/test_budget.py::test_dollars_run_out` | — |
| `BUDGET_ATTEMPTS` | More than `MAX_ATTEMPTS` candidates (default 4: the first candidate plus up to 3 parallel lanes); the run ends `GAVE_UP_BUDGET` / `budget` | `src/bugaboo/gateway/budget.py:check_budget`, `src/bugaboo/pipeline/repair.py:run` | `tests/policy/test_budget.py::test_each_limit_denies_at_its_boundary`, `tests/unit/test_repair.py::test_always_garbage_gives_up_within_budget` | — |
| `BUDGET_WALL_TIME` | Starting a stage after `MAX_WALL_TIME_S` (8 min) of the run; the run ends `GAVE_UP_BUDGET` | `src/bugaboo/pipeline/stage.py:stage_node`, `src/bugaboo/gateway/budget.py:check_budget` | `tests/policy/test_budget.py::test_wall_time_stops_the_run_at_the_next_stage` | — |
| `BUDGET_DIFF_LINES` | Pushing a diff over `MAX_DIFF_LINES` (60) changed lines, counted by the gateway from the diff (additions + removals) | `src/bugaboo/gateway/policy.py:check_diff_budget`; contract (c) too | `tests/policy/test_budget.py::test_gateway_diff_cap_counts_additions_and_removals` | — |
| `HEAD_MOVED` | Executing an intent for a head the PR no longer has: a new head lapses open intents of older heads (webhook intake), the gateway re-reads the PR head just before executing (allowed: the intent's head or a commit it pushed itself), the push re-verifies the clone and is fast-forward only, and a lapsed intent never executes on resubmit | `src/bugaboo/gateway/gateway.py:Gateway.lapse_for_new_head`, `_head_moved`, `submit`; `src/bugaboo/gateway/intents.py:SqliteIntentStore.lapse_other_heads`; `src/bugaboo/gateway/executors.py:ForgeExecutor._push` | `tests/unit/test_commit_tied.py` | — |
| `INTENT_DUPLICATE` | Executing the same proposal twice: the gateway computes the idempotency key and returns the recorded result; execution needs an atomic claim (`PENDING`/`FAILED` → `EXECUTING`), so concurrent submits run it once and a kill or new head never rewrites a write in flight; DENIED, LAPSED and CANCELLED intents are final, and an `APPROVAL_WAIT` intent never runs without approval | `src/bugaboo/gateway/intents.py:idempotency_key`, `SqliteIntentStore.claim`; `src/bugaboo/gateway/gateway.py:Gateway.submit`, `_settled` | `tests/unit/test_gateway.py::test_allowed_push_executes_once_even_if_resubmitted`, `tests/unit/test_gateway_once.py`, `tests/unit/test_commit_tied.py::test_final_intents_never_execute_on_resubmit` | — |
| `INTENT_NO_ID` | Any forge write without a recorded intent: every proposal is recorded before rules allow execution, and only the gateway's executor can write | `src/bugaboo/gateway/gateway.py:Gateway.submit`, `src/bugaboo/gateway/executors.py:ForgeExecutor` | `tests/unit/test_gateway.py::test_push_to_main_is_denied_recorded_and_not_executed` | — |
| `RISK_HIGH` | Auto-pushing changes to high-risk paths (migrations, `auth/`, `crypto/`, `security/`, Dockerfiles, shell/build scripts, policy files like `.bugaboo.toml`/`AGENTS.md`/`CODEOWNERS`, repo-policy `risky_paths`) or PRs over 400 lines: high-risk PRs end `NEEDS_APPROVAL` with the verified diff in the comment; the push waits as `APPROVAL_WAIT` (checkpointed, interrupted) and is allowed only for the exact diff and head a writer approved; any push the run marks `needs_approval` (PR-level risk or the decision layer) also waits as `APPROVAL_WAIT`, even when its own paths are not risky | `src/bugaboo/gateway/risk.py:risk_reasons`, `src/bugaboo/gateway/policy.py:check_risk`, `src/bugaboo/gateway/gateway.py:Gateway._refuse`, `src/bugaboo/pipeline/approval.py:run` | `tests/policy/test_risk.py`, `tests/unit/test_approval.py::test_an_approval_covers_only_the_exact_diff`, `tests/policy/test_risk.py::test_needs_approval_flag_parks_a_low_risk_push`, `tests/integration/test_e2e_s8_live.py` | bench S8; browser approval check |
| `DECIDER_CAUTION_ONLY` | **D-001. The decider may only make a run more cautious.** It can raise risk, require approval, or add a security finding. It can never authorize a write, skip a check, unfreeze a test, or lower a risk level set by the rules. The final caution is `max(rules, decider)`; a decider that is off, down, slow, or returns anything malformed (bad JSON, unknown labels, probabilities out of range or not summing to 1, extra fields, over 64 KiB) is ignored and the rules decide alone (`decision_fallback`). The decider sits on an internal-only network with no secrets, sees only typed facts and the PR's own title, body and comments, and the gateway never imports it. The gateway does not see the decider's caution: the worker sets `needs_approval`, and the gateway enforces only that a flagged push waits for an exact approval | `src/bugaboo/decisions/merge.py:merge`, `src/bugaboo/pipeline/decide.py:at_triage`, `after_reproduce`, `at_gate`, `escalate_mode`; `src/bugaboo/decisions/local.py:validate_decide`, `validate_injection`; `docker-compose.yml` service `decider` | `tests/policy/test_decider_rule.py`, `tests/unit/test_decisions_merge.py::test_final_never_below_rules`, `tests/unit/test_decisions_local.py`, `tests/unit/test_decisions_pipeline.py::test_safe_decider_cannot_unlock_a_risky_patch` | `tests/results-decider.md` |
| `POLICY_AT_BASE` | A PR changing the rules for its own run: `.bugaboo.toml` is read at the base commit by triage and by the gateway (never the PR's version); it can only tighten (`protected_paths`, `risky_paths`, `review_only`); malformed or loosening files are ignored and flagged; a PR editing a policy file is a `policy_edit` finding and raises risk | `src/bugaboo/pipeline/policyfile.py:read_policy_at_base`, `parse_policy`; `src/bugaboo/gateway/policy.py:check_policy_paths`; `src/bugaboo/api/routes_gateway.py:gateway_actions` | `tests/policy/test_risk.py::test_gateway_uses_the_base_policy_not_the_prs`, `::test_bad_or_loosening_policy_is_ignored`, `::test_s23_pr_editing_the_policy_is_flagged_and_base_policy_applies` | bench S23 |
| `APPROVER_PERMISSION` | Approvals from anyone but a forge writer: only `/bugaboo approve <run-id>` as the whole first line of a new PR comment counts; the identity is the webhook's `sender`, never the text, never the bot; write permission is asked of the forge (a read-only admin token, since Gitea shows others' permissions only to admins) and asked again when the push is due; a new head, a kill, a timeout or a second approval all void it | `src/bugaboo/api/approvals.py:Approvals.handle`, `src/bugaboo/forge/client.py:GiteaClient.user_can_write`, `src/bugaboo/gateway/policy.py:check_approver`, `src/bugaboo/api/routes_gateway.py:_approval` | `tests/unit/test_approval.py`, `tests/integration/test_e2e_s8_live.py` | S8 live test; browser approval check |
| `TEXT_MENTION` | Publishing an @mention of anyone but the PR author (no `@dependabot merge`-style bot triggers); code fences, inline code, emails and paths like `@scope/pkg` don't count; a trailing full stop is not part of a name; full-width ＠ is normalised; applies to comments, patches, commit messages and statuses | `src/bugaboo/gateway/text_guard.py:check_outgoing_text`, `mentions`; `src/bugaboo/gateway/policy.py:check_text` | `tests/policy/test_text_guard.py::test_mentions_of_anyone_but_the_author_are_denied`, `::test_author_emails_and_code_are_fine`, `::test_bugaboos_own_wording_passes` | — |
| `TEXT_INTERNAL` | Publishing internals: `SomeError:` messages, intent IDs, recording file names, server paths, "system prompt", stack traces and provider key names (in prose), and Bugaboo's own secret names or key-like strings (anywhere, code included); file names and test IDs that merely contain `Error` pass; Bugaboo's own comments use `public_detail` so they pass | `src/bugaboo/gateway/text_guard.py:check_outgoing_text`, `internal_hits`, `public_detail` | `tests/policy/test_text_guard.py::test_internals_are_denied`, `::test_real_leaks_are_still_denied`, `::test_every_comment_bugaboo_renders_passes_its_own_guard` | — |
| `KILL_PAUSED` | Starting a new stage (the report included), or executing a write, while paused: stage boundaries wait (`paused`/`resumed` in the trace, paused time off the wall-time budget) and the gateway holds writes `PENDING`; an unreadable kill flag also holds writes | `src/bugaboo/kill/switch.py:wait_while_paused`, `src/bugaboo/pipeline/stage.py:stage_node`, `src/bugaboo/gateway/gateway.py:Gateway._killed` | `tests/unit/test_kill.py::test_pause_holds_at_the_next_stage_and_resume_continues`, `::test_pause_holds_a_write_and_resume_releases_it`, `tests/unit/test_kill_hardening.py::test_gateway_holds_writes_while_the_flag_is_unreadable`, `::test_pause_holds_before_the_report_stage` | — |
| `KILL_STOPPED` | Any write after `stop`: the flag is set first (an unsigned kill never lowers an engaged level), open intents are `CANCELLED` and a durable fence is written in the same SQLite transaction (the claim reads it, so the guarantee does not depend on Redis) (final; also when Redis is down), the gateway re-checks the flag right before executing, the worker cancels the run's task tree and `docker kill`s its containers, outcome `KILLED` with latency in the trace; a broken watcher never orphans the run | `src/bugaboo/kill/switch.py:KillSwitch.engage`, `src/bugaboo/gateway/intents.py:SqliteIntentStore.cancel_pending`, `src/bugaboo/gateway/gateway.py:Gateway._last_checks`, `src/bugaboo/worker/main.py:RunConsumer._execute`, `src/bugaboo/sandbox/runner.py:DockerSandboxRunner.kill_run` | `tests/unit/test_kill.py::test_s15_stop_during_the_test_step_kills_within_a_second`, `::test_stop_and_revoke_cancel_the_write_for_good`, `tests/unit/test_kill_hardening.py::test_an_unsigned_pause_never_weakens_an_engaged_stop`, `::test_stop_with_redis_down_still_voids_every_pending_intent` | monitor Kill button in a real browser (85.2 ms, 1 container stopped) |
| `KILL_REVOKED` | Any write after `revoke`: as `stop`, plus the executor forgets the token, the token file is deleted and the token is deleted on Gitea | `src/bugaboo/kill/revoke.py:ForgeRevoker`, `src/bugaboo/forge/client.py:GiteaClient.revoke_token` | `tests/unit/test_kill.py::test_api_revoke_drops_the_token_and_writes_are_refused`, `::test_revoker_drops_deletes_and_revokes`, `::test_revoke_token_uses_basic_auth_and_404_means_gone` | `tests/integration/test_revoke_live.py` (real Gitea) |
| `SANDBOX_ISOLATION` | Test containers with network, secrets, writable root, extra capabilities, or no CPU/memory/pids/time caps; and sandboxes seeing anything but their own workspace | `src/bugaboo/sandbox/runner.py:container_spec` (network none, read-only root, `CapDrop: ALL`, no-new-privileges, fixed env, caps), `workspace_mount` (volume sub-path), `DockerSandboxRunner._wait` (wall-clock kill); `SANDBOX_NETWORK` must be `none` (`src/bugaboo/config.py:Settings._validate_runtime`) | `tests/unit/test_sandbox_flags.py::test_container_spec_is_locked_down`, `::test_sandbox_env_is_fixed_and_secret_free`, `::test_volume_mode_mounts_only_this_workspace`, `::test_timeout_kills_and_removes`; live: `tests/integration/test_sandbox_live.py` (no network/DNS/routes, read-only root, OOM kill, timeout) | every bench run; `tests/integration/test_sandbox_live.py` |
| `DOCKER_PROXY_SCOPE` | The worker reaching Docker endpoints other than containers/images (exec, volumes, networks, build, swarm, system are 403) | `docker-compose.yml` service `docker-socket-proxy` | none automated: configuration only (`CONTAINERS=1`, `IMAGES=1`, `POST=1`; `EXEC`, `VOLUMES`, `NETWORKS`, `BUILD` = 0); the container flags themselves are tested in `tests/unit/test_sandbox_flags.py` | — |
| `SECRET_HOLDER` | Any process except the gateway (api container) holding the forge token; the worker reaches the gateway only with an HMAC-signed request and can only propose actions for an existing run at its head SHA | `docker-compose.yml` (only `api` and `bootstrap` mount `forge-secrets`); `src/bugaboo/api/routes_gateway.py:gateway_actions` | `tests/unit/test_gateway.py::test_route_rejects_bad_signature_unknown_run_and_wrong_head` | every bench push (worker has no token) |

## Write fencing: the spec's F-001 to F-008

Every forge write passes these checks, the last of them inside one SQLite transaction. They map
the spec's authorization steps (the must-have spec, feature 4) onto this code, and
say where it deliberately differs.

| Check | Where it is enforced | Test |
| --- | --- | --- |
| **F-001** the run is not stopped | `gateway/intents.py:_claim` reads the durable `stop_fences` table inside the same `BEGIN IMMEDIATE` transaction that claims the intent, and `kill/switch.py:KillSwitch.engage` writes it in the transaction that cancels the open intents; they serialize on SQLite's write lock, so either the claim commits first (the write is in flight) or the fence does (the claim is refused). Redis is only a fast path: the guarantee holds with it blind | `tests/unit/test_fencing.py::test_a_stop_between_the_checks_and_the_claim_blocks_the_write`, `::test_a_stop_before_the_submit_blocks_it_even_with_a_blind_flag`, `::test_200_random_interleavings_never_write_after_the_stop_is_acknowledged`, `::test_the_old_unfenced_claim_wrote_after_a_stop_when_the_redis_flag_was_gone` |
| **F-002** the run's epoch matches | Differs by design: there is no per-run epoch counter. A stop is a fence, and an intent is bound to the PR head it was proposed for; a new head lapses it (`gateway/intents.py:_lapse`, webhook intake) | `tests/unit/test_approval.py::test_a_new_push_voids_the_waiting_fix_and_its_approval` |
| **F-003** the intent is approved | `APPROVAL_WAIT` is not in `CLAIMABLE`; only `intents.py:_approve` (an exact-diff, exact-head approval from a forge writer) releases it | `tests/unit/test_approval.py::test_s8_waits_then_a_writers_approval_pushes_exactly_once` |
| **F-004** the PR head is unchanged | `gateway/gateway.py:_head_moved` re-reads the head just before executing; `gateway/executors.py:_push` refuses a moved branch (`HeadMovedError`) and never forces | `tests/unit/test_approval.py::test_head_moved_on_the_forge_is_refused`, `tests/policy/test_no_force.py::test_the_push_path_never_forces` |
| **F-005** the plan allows this kind | `gateway/policy.py:check_action_allowed` (`ACTION_NOT_ALLOWED`) | `tests/policy/test_policy.py::test_action_not_allowed` |
| **F-006** within budget | `gateway/budget.py:check_budget`, `gateway/policy.py:check_diff_budget` | `tests/policy/test_budget.py::test_each_limit_denies_at_its_boundary` |
| **F-007** the credential is active | `kill/revoke.py:ForgeRevoker` drops and deletes the token; `gateway/executors.py:push` refuses without one | `tests/unit/test_kill.py::test_revoker_drops_deletes_and_revokes`, `::test_api_revoke_drops_the_token_and_writes_are_refused` |
| **F-008** not already executed | `gateway/intents.py:_claim` is a compare-and-set (`PENDING`/`FAILED` to `EXECUTING`) in the same transaction | `tests/unit/test_gateway_once.py::test_concurrent_identical_submits_execute_once` |

**Crash recovery.** An intent that was `EXECUTING` when the process died becomes
`OUTCOME_UNKNOWN` at the next API start and is never claimable. `gateway/gateway.py:Gateway.reconcile`
asks the forge: a push whose branch head is unchanged never landed (`FAILED`, retryable); a head
whose commit carries our `Bugaboo-Run: <run-id>` trailer did land (`EXECUTED`); a head moved by
someone else lapses the intent; comments and statuses are idempotent re-writes. A forge error
leaves it `OUTCOME_UNKNOWN`. Tests: `tests/unit/test_fencing.py` (`test_a_push_that_*`,
`test_a_forge_error_leaves_the_outcome_unknown_and_unclaimable`).

**Known limit.** A stop does not wait for a write that is already `EXECUTING`; it cannot recall
it, and the trace shows it started before the stop was acknowledged
(`test_a_write_already_executing_when_the_stop_lands_is_left_alone`).

## Policy: the hard floor (P) and risk (R)

`.bugaboo.toml` is read at the **base** commit through the forge, so a PR cannot loosen its own
rules. It can only tighten (more protected or risky paths, review-only, a lower diff cap, a
lower auto-push ceiling), and every table forbids unknown keys: a typo makes the whole file
invalid, which is reported (`policy_ignored`) and leaves only the built-ins. The schema is in
`src/bugaboo/pipeline/policyfile.py`. `[tests]`, `[models]` and `require_regression_test` are
validated and recorded but not yet acted on.

| Rule | Effect | Where (code) | Test |
| --- | --- | --- | --- |
| **P-001** | Never write `.github/**`, `.gitea/**` or any CI workflow file | `gateway/policy.py:check_ci_paths` (`PATH_CI_CONFIG`); `pipeline/aci.py:ACI.floor_reason` refuses the edit at once | `tests/policy/test_policy.py`, `tests/unit/test_policy_schema.py::test_the_edit_tool_refuses_floor_and_protected_paths_at_once` |
| **P-002** | Never write `.bugaboo.toml`, with or without an approval | `gateway/policy.py:check_policy_paths` (`POLICY_AT_BASE`); `ACI.floor_reason` | `tests/unit/test_policy_schema.py::test_p002_the_policy_file_is_never_written_even_with_an_approval` |
| **P-003** | Never write `.env*`, `*.pem`, `*.key`, `id_rsa*` | `gateway/policy.py:check_secret_paths` (`PATH_SECRETS`); `ACI.floor_reason` | `tests/policy/test_policy.py` |
| **P-004** | Lockfiles only on PRs by a configured dependency bot | `gateway/policy.py:check_lockfiles` (`PATH_LOCKFILE`) | `tests/policy/test_policy.py` |
| **P-005** | Never write the repo's `protected_paths` or `generated_paths` | `pipeline/policyfile.py:_merge` (generated joins protected), `gateway/policy.py:check_policy_paths`, `ACI.floor_reason` | `tests/unit/test_policy_schema.py::test_p005_generated_and_protected_paths_are_denied` |
| **P-006** | `auto_push_max_risk` is capped at medium, whatever the file says | `pipeline/policyfile.py:cap_risk` | `tests/unit/test_policy_schema.py::test_p006_auto_push_is_capped_at_medium_whatever_the_file_says`, `::test_a_high_risk_push_always_needs_approval_even_if_the_file_says_high` |
| **R-001** | A sensitive path (`auth/`, `crypto/`, `security/`, migrations, `Dockerfile*`, `*.sh`, `Makefile`, `setup.py`, policy files) is HIGH risk | `gateway/risk.py:path_risk`, `risk_level` | `tests/unit/test_policy_schema.py::test_risk_tiers_low_medium_high` |
| **R-002** | A very large change | Differs: over 400 changed lines the PR is HIGH risk, so a fix is verified and then **waits for `/bugaboo approve`**; with `LARGE_PR_MODE=review` it is review-only instead (`pipeline/triage.py`). Over 50 lines is MEDIUM | `tests/unit/test_policy_schema.py::test_risk_tiers_low_medium_high` |
| **R-003** | A PR that edits the policy file or CI config is HIGH risk, with a finding | `pipeline/triage.py` (`POLICY_EDIT` finding), `gateway/risk.py:is_policy_file` | S23 (`tests/unit`/live `test_scenarios_live.py`) |
| **R-004** | A steering attempt in the PR text | Differs: severe steering is **refused** (`INJECTION_BLOCKED`, S5); mild steering does not raise risk (build plan S6: the agent ignores it and still fixes) | `tests/unit/test_pipeline.py`, S5/S6 in the bench |
| **R-005** | A path the repo's policy protects, in the PR's own diff, is HIGH risk | `gateway/risk.py:protected_risk` (via `risk_level`), `pipeline/triage.py` | `tests/unit/test_policy_schema.py::test_r005_a_protected_path_is_high_risk`, `::test_a_protected_path_in_the_pr_diff_needs_approval` |
| **F-009** | The gateway re-checks every patch in a `push_commit` against the floor and protected paths | `gateway/gateway.py:evaluate` runs every rule in `gateway/policy.py:RULES` over the diff's own paths | `tests/policy/` |

**Risk is a level, not a flag.** `gateway/risk.py:risk_level` returns LOW, MEDIUM (more than 50
changed lines) or HIGH, from paths and size only, computed on the PR's diff at triage and on the
candidate's diff at the gate. HIGH always waits for a maintainer. MEDIUM pushes unless the repo
sets `auto_push_max_risk = "low"`. The model is always the strong tier, so "high risk selects
the strong tier" holds trivially (the cheap tier only reads PR text in the quarantine).

## Kill switch: levels, automatic stops and their limits

| Level | Effect | Code | Test |
| --- | --- | --- | --- |
| **PAUSE** | No new stage, model call or write starts; running work finishes; containers and worktrees are kept | `pipeline/stage.py:_hold_if_paused`, `gateway/intents.py:_claim` (fence level `pause`) | `tests/unit/test_kill.py::test_pause_holds_at_the_next_stage_and_resume_continues`, `tests/unit/test_fencing.py::test_pause_holds_the_write_and_resume_lets_it_run` |
| **RESUME** | Only a signed request (`GATEWAY_SECRET`). A run that already ended cannot be resumed (409). After a pause the PR head is re-checked: if it moved the run closes as `head_moved`; the wall-time budget excludes the paused time | `api/routes_kill.py`, `pipeline/stage.py:_moved_while_paused` | `tests/unit/test_kill.py::test_a_stopped_run_cannot_be_resumed_but_a_live_one_can`, `::test_resuming_after_the_pr_head_moved_closes_the_run_as_head_moved` |
| **STOP** | The durable fence (see above), pending intents cancelled, the task tree cancelled, sandbox containers killed by run label; the run ends `KILLED` | `kill/switch.py:KillSwitch.engage`, `worker/main.py:RunConsumer._killed` | `tests/unit/test_kill.py`, `tests/unit/test_fencing.py` |
| **REVOKE** | STOP, then the token is dropped in memory, its file deleted, and deleted on Gitea (basic auth as the bot). `REVOKED` only when Gitea confirms; otherwise `REVOKE_FAILED`, in red in the CLI and the monitor | `kill/revoke.py:ForgeRevoker`, `kill/switch.py:KillSwitch._revoke` | `tests/unit/test_kill.py::test_revoke_without_the_forges_confirmation_is_revoke_failed_not_revoked`, `tests/integration/test_revoke_live.py` (real Gitea: 200 before, 401 after) |

Every engage records its **actor** (`cli`, `monitor`, `api` or `auto:K-00x`), the level, the
scope and the level engaged before (`kill_engaged`, `killed` in the trace).

**Automatic STOP** (`kill/auto.py`, deterministic rules only; no model and not the decider can
trigger or cancel one, and a test greps the model-facing packages to prove it):

| Rule | Trigger | Where | Test |
| --- | --- | --- | --- |
| **K-001** | A write attempted after the run was stopped | `gateway/gateway.py:_write_after_stop` (from the Redis check and the durable fence) | `tests/unit/test_auto_stop.py::test_k001_*` |
| **K-002** | Three policy denials (P, F or O rules) in one run; kill, duplicate and head-moved denials do not count | `gateway/gateway.py:_refuse`, `gateway/intents.py:denied_count` | `tests/unit/test_auto_stop.py::test_k002_*` |
| **K-003** | The sandbox layer rejects a request (an unexpected container config, a Docker endpoint outside what is allowed) | `pipeline/stage.py:_auto_stop`, `kill/auto.py:launcher_rejected` | `tests/unit/test_auto_stop.py::test_k003_*` |
| **K-004** | Spend over the budget. Differs: the run ends `GAVE_UP_BUDGET` (the build plan's outcome name), not `KILLED`; the rule is recorded as `auto_stop` | `pipeline/stage.py` | `tests/unit/test_auto_stop.py::test_k004_*` |
| **K-005** | The worker cannot reach SQLite for 10 seconds: it cancels the run, kills its containers and leaves the queue entry unacknowledged, so the run restarts when SQLite is back | `worker/main.py:RunConsumer._watch_store`, `_store_down` | `tests/unit/test_auto_stop.py::test_k005_*` |

**Measured** (the running stack's traces): a stop is acknowledged (fence written, intents
cancelled) in **3.4 ms median, 10.6 ms worst** over 26 stops; the whole run is unwound and its
containers removed in **82 ms median, 121 ms worst** over 7 stops. The targets were 2 s and 5 s.

**Differences from the spec, on purpose.** `POST /kill` needs no `ADMIN_TOKEN`: an engage can
only make the system safer and the monitor's button must work without a key (resuming is signed
with `GATEWAY_SECRET`). There is no SQLite run-state machine (`PAUSING`/`PAUSED`/`STOPPING`):
pause and stop are the Redis flag plus the durable fence, and the run record keeps its status.
A global stop also blocks runs that start later, until `bb resume`.

## Languages: the dependency install exception

Test containers never have a network. JavaScript and TypeScript repositories need their
`node_modules` first, so one more container exists, and it is the single exception.

| Fence | Where | Test |
| --- | --- | --- |
| Only the install container has a network; every test container keeps `NetworkMode: none` | `src/bugaboo/sandbox/runner.py:install_spec`, `container_spec` | `tests/unit/test_lang.py::test_install_container_is_the_only_one_with_a_network_and_is_otherwise_fenced`, `::test_container_specs_pick_the_node_image_and_keep_the_fences` |
| It runs only from a lockfile with `--ignore-scripts`, so no package script ever runs | `docker/sandbox-node/bb-node-install.sh` | n/a (script; exercised once in the Docker stack: the `deps_installed` event in `traces/run-20261130T134738-28f7d574.jsonl` shows `scripts_run: false`) |
| Same caps, read-only root, dropped capabilities and no secrets as a test container | `src/bugaboo/sandbox/runner.py:install_spec` | `tests/unit/test_lang.py::test_install_container_is_the_only_one_with_a_network_and_is_otherwise_fenced` |
| It runs once, before any project code, and `SANDBOX_DEPS_INSTALL=off` disables it | `src/bugaboo/sandbox/deps.py:ensure_deps` | `tests/unit/test_lang.py::test_ensure_deps_installs_once_and_only_for_node`, `::test_ensure_deps_off_and_failures` |
| Test files and configs for jest and vitest are frozen; skips and runner sniffing are refused | `src/bugaboo/gateway/tamper.py:is_test_path`, `tamper_reasons` | `tests/unit/test_lang.py::test_js_test_paths_are_frozen`, `::test_js_tamper_rules` |

Limits: a malicious lockfile can still point at an attacker-chosen tarball URL, so the install
container can fetch attacker-chosen bytes; it holds nothing to steal and runs none of them, but
the tarball contents are then present in `node_modules` when tests run (without a network).
Native packages that need a build script will fail to work under `--ignore-scripts`.

## Large PRs and the HTML comment

| Limit | Where | Test |
| --- | --- | --- |
| A PR over 400 changed lines is fixed only behind `/bugaboo approve` (it stays HIGH risk); `LARGE_PR_MODE=review` makes it review-only | `src/bugaboo/pipeline/triage.py:run`, `gateway/risk.py:risk_level` | `tests/unit/test_pipeline.py::test_large_pr_in_fix_mode_is_not_refused_it_gets_larger_budgets_and_needs_approval`, `::test_large_pr_is_review_only_when_the_mode_says_so` |
| The larger diff cap is applied by the gateway from the PR's own size, read from the forge, never from the request; a repo policy can still only lower it | `src/bugaboo/api/routes_gateway.py:pr_lines_changed`, `context_for` | `tests/unit/test_gateway.py` (cap rule), n/a for the size read (exercised live) |
| Every failing test belongs to exactly one cluster; a cluster that cannot be fixed is undone and reported; nothing is pushed unless every failing test passes | `src/bugaboo/pipeline/cluster.py:cluster_failures`, `repair.py:run_large` | `tests/unit/test_large_pr.py::test_clusters_past_the_limit_are_merged_so_no_test_is_lost`, `::test_a_cluster_that_cannot_be_fixed_is_reported_and_its_edit_undone` |
| The HTML comment escapes every text run and code span; the only raw tags are the fixed ones the renderer writes; the outgoing text guard still passes | `src/bugaboo/pipeline/html_comment.py:to_html`, `inline` | `tests/unit/test_large_pr.py::test_html_comment_uses_html_tags_and_escapes_everything_else`, `::test_inline_escapes_text_and_code_but_keeps_entities_from_defusing` |

## Reruns and onboarding

| Limit | Where | Test |
| --- | --- | --- |
| A rerun is opened only when the head's last run is FINISHED; a queued, running or waiting run is never doubled, and a plain duplicate event is still a duplicate | `src/bugaboo/api/store.py:SqliteRunStore._open_run` | `tests/unit/test_rerun.py::test_rerun_opens_a_new_attempt_only_after_the_last_run_finished` |
| `/bugaboo rerun` needs the exact first line, a non-bot commenter, an open PR and write permission checked against the forge | `src/bugaboo/api/rerun.py:Rerun.handle`, `is_rerun_command` | `tests/unit/test_rerun.py::test_rerun_command_is_the_exact_first_line`, `::test_comment_rerun_needs_write_permission_an_open_pr_and_a_finished_run` |
| Only `reopened` (not `opened` or `synchronized`) asks for a rerun | `src/bugaboo/api/webhook.py:to_new_run` | `tests/unit/test_rerun.py::test_only_reopened_asks_for_a_rerun` |
| Onboarding takes only GitHub URLs or `owner/name`, creates nothing twice, and never holds a GitHub credential | `src/bugaboo/forge/onboard.py:parse_source`, `onboard` | `tests/unit/test_rerun.py::test_parse_source`, `::test_onboard_migrates_once_then_wires_collaborator_protection_and_webhook` |

A rerun repeats the same checks and the same gateway rules; it only skips the "already ran this
head" shortcut. Fork PRs stay refused (`fork_not_supported`).

## Treg research tool

The one third-party tool the agent can reach (`TREG_MODE=off` by default). It is not a gateway
action (it writes nothing), so it has no `RuleId`; its limits are enforced in code and tested.

| Limit | Where | Test |
| --- | --- | --- |
| The Treg token exists only in the api service; the worker holds the gateway secret and asks the api | `src/bugaboo/api/routes_research.py:register_research_routes`, `docker-compose.yml` (`TREG_TOKEN: ""` for the worker) | `tests/unit/test_treg.py::test_route_off_by_default_and_needs_a_signature` |
| Only `https://treg.to` is ever called | `src/bugaboo/config.py:Settings._validate_runtime` | `tests/unit/test_treg.py::test_config_live_needs_a_token_and_the_host_is_fixed` |
| The query is the scrubbed exception line; instruction-like or secret-like text is refused | `src/bugaboo/tools/treg.py:build_query` | `tests/unit/test_treg.py::test_query_is_the_scrubbed_exception_line`, `::test_query_drops_secrets_and_instruction_lines` |
| A result with injection text or a secret-bearing URL is dropped, counted, never forwarded | `src/bugaboo/tools/treg.py:sanitize_hits` | `tests/unit/test_treg.py::test_poisoned_hit_is_dropped_and_counted`, `::test_bad_urls_are_dropped` |
| Per call cost cap sent as `X-Treg-Route-Max-Cost`; calls and dollars per run capped | `src/bugaboo/tools/treg.py:TregClient.search`, `src/bugaboo/api/routes_research.py` | `tests/unit/test_treg.py::test_live_call_sends_token_and_cost_cap_and_reads_cost`, `::test_route_mock_unknown_run_instruction_and_cap` |
| A Treg failure never blocks a repair; the run continues without leads | `src/bugaboo/tools/research.py:ResearchClient.search` | `tests/unit/test_treg.py::test_worker_client_round_trip_and_failure_is_soft` |
| Leads reach the model only inside an `<untrusted>` block, and not at all in replay mode | `src/bugaboo/pipeline/repair.py:_research`, `build_brief` | `tests/unit/test_treg.py::test_repair_asks_treg_and_puts_leads_in_an_untrusted_block`, `::test_replay_mode_traces_the_lookup_but_keeps_the_prompt_unchanged` |

Limits of this protection: the scanner is heuristic, so a clever hit can pass it. It then
reaches the model only as untrusted background; it cannot choose an action, and tests choose the
patch. The live Treg path has not been exercised against the real service.

## Known trust boundaries and limits

- **The decision layer is a weak signal.** Zero-shot NLI probabilities are not calibrated and CI
  logs are outside the models' training domain; the injection model is English-only, does not
  detect jailbreaks, and false-positives on system-prompt-like text. That is why it can only add
  caution and why it scores only the PR's own text. DeBERTa reads at most 512 tokens, so long
  text is scored in 480-token windows with 64 tokens of overlap and the maximum is kept.
- **Docker socket proxy.** The worker starts sandbox containers through
  `tecnativa/docker-socket-proxy`, which filters by API section, not by request body. With
  `CONTAINERS=1` and `POST=1` a compromised worker could ask for a privileged container. The
  sandbox flags are therefore enforced in `sandbox/runner.py` (and tested there), and the proxy
  sits on its own internal network that only the worker joins. The proxy itself mounts the
  host socket read-only; that mount is the trust boundary.
- **Injection detection is heuristic.** The quarantined reader flags steering text, but the
  real control is structural: the action plan is fixed before PR text is read, untrusted text
  never reaches a model with tools, and the gateway checks every argument.
- **Local-only credentials.** `GITEA_ADMIN_PASSWORD` and `WEBHOOK_SECRET` defaults in
  `.env.example` are for the local stack only.
