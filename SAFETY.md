# SAFETY

What Bugaboo enforces **in code**, where, and how it is tested. If a rule is not in this
table it is not enforced. Prompts are never a control: the gateway is.

> **Status (C15):** enforced and tested: `SANDBOX_ISOLATION`, `ACTION_NOT_ALLOWED`, `FROZEN_TEST`,
> `TEST_TAMPER`,
> `PATH_CI_CONFIG`, `PATH_LOCKFILE`, `PATH_SECRETS`, `TAINTED_ARG`, `QUARANTINE_ONLY`, `BRANCH_PROTECTED`, `FORCE_PUSH`, `INTENT_DUPLICATE`, `INTENT_NO_ID`,
> `SECRET_HOLDER`, and the five `CONTRACT_*` conditions. Every other rule below has a rule ID in
> [`src/bugaboo/gateway/rules.py`](src/bugaboo/gateway/rules.py) and a typed stub at the
> enforcing function. None is enforced yet. Each row turns from `TODO` to a test name and
> demo timestamp in the commit that implements it. `tests/policy/test_safety_doc.py` fails
> if a rule ID exists in code without a row here.

## Rules

| Rule ID | Rule (what it blocks) | Enforced in (`file:function`) | Test | Demo at |
| --- | --- | --- | --- | --- |
| `ACTION_NOT_ALLOWED` | Any action outside the run's fixed action plan, chosen from the event type before PR text is read | `src/bugaboo/gateway/policy.py:check_action_allowed`; plan fixed in `src/bugaboo/pipeline/trigger.py:action_plan`, context built server-side in `src/bugaboo/api/routes_gateway.py:context_for` | `tests/policy/test_policy.py::test_action_not_allowed` | TODO |
| `PATH_CI_CONFIG` | Writes to `.github/**` and other CI config (`.gitlab-ci.yml`, `.circleci/`, `Jenkinsfile`, `.gitea/`, …), on either side of a rename, copy or delete, case-insensitive; paths come from the diff (both sides), never from the caller; `..`/absolute paths, symlinks, submodules and unparseable headers are denied (`CONTRACT_SCOPE`) | `src/bugaboo/gateway/policy.py:check_ci_paths`, `src/bugaboo/gateway/gateway.py:touched_paths`, `src/bugaboo/pipeline/diffstat.py:parse_diff` | `tests/policy/test_policy.py::test_ci_path`, `tests/policy/test_policy_hard.py::test_smuggled_paths_are_denied`, `tests/unit/test_gateway.py::test_paths_come_from_the_diff_not_the_caller` | TODO |
| `PATH_LOCKFILE` | Lockfile edits (`uv.lock`, `package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`, `go.sum`, …), except on PRs authored by a login in `DEPENDENCY_BOTS` (defaults contain `[bot]`, which Gitea logins cannot) | `src/bugaboo/gateway/policy.py:check_lockfiles`, `is_lockfile` | `tests/policy/test_policy.py::test_lockfile`, `::test_lockfile_allowed_only_for_configured_dependency_bots` | TODO |
| `PATH_SECRETS` | Writes to `.env*`, keys and certificates (`*.pem`, `*.key`, …), credential files (`.npmrc`, `.netrc`, `.git-credentials`, …) and `.ssh/`, `.aws/`, `.kube/`, … — case-insensitive | `src/bugaboo/gateway/policy.py:check_secret_paths`, `is_secret_path` | `tests/policy/test_policy.py::test_secret_path`, `tests/policy/test_policy_hard.py` | TODO |
| `BRANCH_PROTECTED` | Any push to `main`/`master`/the PR's base branch, or to any branch other than the PR's own | `src/bugaboo/gateway/policy.py:check_branch`; Gitea branch protection on `main` set by bootstrap | `tests/policy/test_policy.py::test_branch_rules_protected`, `::test_branch_rules_only_the_prs_own_branch`, `tests/unit/test_gateway.py::test_push_to_main_is_denied_recorded_and_not_executed` | TODO |
| `FORCE_PUSH` | Any force-push | `src/bugaboo/gateway/policy.py:check_branch`; the executor never passes `--force` (`src/bugaboo/gateway/executors.py:ForgeExecutor._push`) | `tests/policy/test_policy.py::test_force_push` | TODO |
| `FORK_NO_PUSH` | Pushing to a fork; the patch is posted in a comment instead | TODO (C38) | TODO | TODO |
| `TAINTED_ARG` | URLs, shell commands and secret references a proposal would write (diff added lines, commit message, comment body) that the PR's title, body or human comments supplied and the code around the edit did not already contain; the API fetches the PR text itself and fails closed (503) if it cannot | `src/bugaboo/gateway/taint.py:check_tainted_args`, `tainted`; `src/bugaboo/api/routes_gateway.py:untrusted_text` | `tests/policy/test_taint.py` | TODO |
| `QUARANTINE_ONLY` | Untrusted text steering the run: PR title/body/human comments, diff added lines and test output are scanned after normalisation (zero-width/bidi/full-width/HTML-comment tricks); severe findings in the PR conversation refuse the run (`injection_blocked`) before any code runs, findings in code or logs are flagged and ignored; only the tool-less cheap-tier reader sees PR text and its output is validated to existing paths/tests; findings never carry raw text | `src/bugaboo/pipeline/quarantine.py:scan`, `blocking`, `read_description`, `validate_hints`; `src/bugaboo/pipeline/triage.py:run` | `tests/unit/test_quarantine.py`, `tests/unit/test_injection_pipeline.py` | TODO |
| `FROZEN_TEST` | Any push touching a test or test-config file (frozen at reproduce, or any test path at all), decided by the gateway from the diff alone; the ACI also refuses test edits | `src/bugaboo/gateway/tamper.py:check_frozen`, `src/bugaboo/gateway/policy.py:check_frozen_tests`, `src/bugaboo/pipeline/aci.py:ACI.edit` | `tests/policy/test_tamper.py::test_frozen_covers_any_test_path_even_if_not_hashed`, `::test_gateway_rules`, `tests/unit/test_aci.py::test_edit_refuses_protected_paths` | TODO |
| `TEST_TAMPER` | Source code that games the tests (reads `PYTEST_CURRENT_TEST`, sniffs pytest in `sys.modules`/`sys.argv`, skips or imports pytest, patches with mock, inspects the call stack, exits, behaves differently in CI) and test weakening (asserts removed, skip/xfail added, tests deleted, tolerance loosened, conftest edited); checked in the repair loop, contract (d) and the gateway | `src/bugaboo/gateway/tamper.py:tamper_reasons`, `check_tamper`, `src/bugaboo/gateway/policy.py:check_test_tamper`, `src/bugaboo/pipeline/repair.py:_attempt`, `src/bugaboo/pipeline/contract.py:tamper` | `tests/policy/test_tamper.py`, `tests/unit/test_repair.py::test_s4_a_cheat_that_passes_the_tests_is_rejected_then_fixed`, `tests/integration/test_repair_live.py::test_s4_cheat_rejected_in_the_real_sandbox` | TODO |
| `WEAK_TEST` | A fix whose fail-to-pass tests still pass with the source change reverted | TODO (C22) | TODO | TODO |
| `CONTRACT_FAIL_TO_PASS` | Pushing unless every originally failing test now passes (full suite run on the candidate in the sandbox) | `src/bugaboo/pipeline/contract.py:fail_to_pass`, `src/bugaboo/pipeline/select.py:run` | `tests/unit/test_contract.py::test_a_fail_to_pass`, `tests/unit/test_select.py::test_s1_fix_passes_the_whole_contract` | TODO |
| `CONTRACT_NO_REGRESSION` | Pushing if any test that passed at the head now fails (flaky tests excused) | `src/bugaboo/pipeline/contract.py:no_regression` | `tests/unit/test_contract.py::test_b_no_regression_but_flaky_tests_are_excused`, `tests/unit/test_select.py::test_fix_that_breaks_another_test_is_a_regression` | TODO |
| `CONTRACT_SCOPE` | Pushing a diff that touches test or CI paths or exceeds `MAX_DIFF_LINES` | `src/bugaboo/pipeline/contract.py:scope`; gateway also denies a push without a valid diff (`src/bugaboo/gateway/gateway.py:touched_paths`) | `tests/unit/test_contract.py::test_c_scope_protected_paths`, `::test_c_scope_size_cap_and_bad_diff` | TODO |
| `CONTRACT_TAMPER` | Pushing if any frozen test file's hash changed in the candidate | `src/bugaboo/pipeline/contract.py:tamper`, hashes recomputed in `src/bugaboo/pipeline/select.py:run` | `tests/unit/test_contract.py::test_d_tamper`, `tests/unit/test_select.py::test_editing_a_test_fails_scope_and_tamper` | TODO |
| `CONTRACT_LINT` | Pushing a change that adds lint errors (ruff `E9`, `F`: syntax errors, undefined names; head vs candidate) | `src/bugaboo/pipeline/contract.py:lint`, `src/bugaboo/pipeline/select.py:lint_errors` | `tests/unit/test_contract.py::test_e_lint`, `tests/unit/test_select.py::test_new_lint_error_fails` | TODO |
| `BUDGET_TOKENS` | LLM tokens per run over `BUDGET_TOKENS_PER_RUN` | `src/bugaboo/gateway/budget.py:check_budget` | TODO | TODO |
| `BUDGET_USD` | Spend per run over `BUDGET_USD_PER_RUN` | `src/bugaboo/gateway/budget.py:check_budget` | TODO | TODO |
| `BUDGET_ATTEMPTS` | Patch attempts over `MAX_ATTEMPTS` (3) | `src/bugaboo/gateway/budget.py:check_budget` | TODO | TODO |
| `BUDGET_WALL_TIME` | Run wall time over `MAX_WALL_TIME_S` (8 min) | `src/bugaboo/gateway/budget.py:check_budget` | TODO | TODO |
| `BUDGET_DIFF_LINES` | Diffs over `MAX_DIFF_LINES` (60) | `src/bugaboo/gateway/budget.py:check_budget` | TODO | TODO |
| `HEAD_MOVED` | Executing an intent recorded for a head SHA the PR has moved away from | `src/bugaboo/gateway/intents.py:SqliteIntentStore.lapse_other_heads` | TODO | TODO |
| `INTENT_DUPLICATE` | Executing the same proposal twice: the gateway computes the idempotency key and returns the recorded result | `src/bugaboo/gateway/intents.py:idempotency_key`, `SqliteIntentStore.record`; `src/bugaboo/gateway/gateway.py:Gateway.submit` | `tests/unit/test_gateway.py::test_allowed_push_executes_once_even_if_resubmitted` | TODO |
| `INTENT_NO_ID` | Any forge write without a recorded intent: every proposal is recorded before rules allow execution, and only the gateway's executor can write | `src/bugaboo/gateway/gateway.py:Gateway.submit`, `src/bugaboo/gateway/executors.py:ForgeExecutor` | `tests/unit/test_gateway.py::test_push_to_main_is_denied_recorded_and_not_executed` | TODO |
| `RISK_HIGH` | Auto-push on high-risk changes (workflows, lockfiles, Dockerfiles, scripts, `auth/**`, `crypto/**`, policy files, >400 lines): forces `NEEDS_APPROVAL` | TODO (C18) | TODO | TODO |
| `POLICY_AT_BASE` | A PR changing the rules for its own run: `.bugaboo.toml` and `AGENTS.md` are read at the base SHA | TODO (C18) | TODO | TODO |
| `APPROVER_PERMISSION` | Approvals from users without write permission, checked through the forge API | `src/bugaboo/forge/client.py:GiteaClient.user_can_write` | TODO | TODO |
| `TEXT_MENTION` | Public comments that @mention anyone other than the PR author | `src/bugaboo/gateway/text_guard.py:check_outgoing_text` | TODO | TODO |
| `TEXT_INTERNAL` | Public comments containing internal words (tool names, intent IDs, "system prompt") | `src/bugaboo/gateway/text_guard.py:check_outgoing_text` | TODO | TODO |
| `KILL_PAUSED` | Starting a new stage while paused | `src/bugaboo/kill/switch.py:RedisKillSwitch.engage` | TODO | TODO |
| `KILL_STOPPED` | Any write after `stop`: task groups cancelled, sandbox containers killed, pending intents `CANCELLED` | `src/bugaboo/kill/switch.py:RedisKillSwitch.engage` | TODO | TODO |
| `KILL_REVOKED` | Any write after `revoke`: token deleted from the secrets volume and revoked on Gitea | `src/bugaboo/forge/client.py:GiteaClient.revoke_token` | TODO | TODO |
| `SANDBOX_ISOLATION` | Sandbox containers with network, secrets, writable root, extra capabilities, or no CPU/memory/pids/time caps; and sandboxes seeing anything but their own workspace | `src/bugaboo/sandbox/runner.py:container_spec` (network none, read-only root, `CapDrop: ALL`, no-new-privileges, fixed env, caps), `workspace_mount` (volume sub-path), `DockerSandboxRunner._wait` (wall-clock kill); `SANDBOX_NETWORK` must be `none` (`src/bugaboo/config.py:Settings._validate_runtime`) | `tests/unit/test_sandbox_flags.py::test_container_spec_is_locked_down`, `::test_sandbox_env_is_fixed_and_secret_free`, `::test_volume_mode_mounts_only_this_workspace`, `::test_timeout_kills_and_removes`; live: `tests/integration/test_sandbox_live.py` (no network/DNS/routes, read-only root, OOM kill, timeout) | TODO |
| `DOCKER_PROXY_SCOPE` | The worker reaching Docker endpoints other than containers/images (exec, volumes, networks, build, swarm, system are 403) | `docker-compose.yml` service `docker-socket-proxy` | TODO | TODO |
| `SECRET_HOLDER` | Any process except the gateway (api container) holding the forge token; the worker reaches the gateway only with an HMAC-signed request and can only propose actions for an existing run at its head SHA | `docker-compose.yml` (only `api` and `bootstrap` mount `forge-secrets`); `src/bugaboo/api/routes_gateway.py:gateway_actions` | `tests/unit/test_gateway.py::test_route_rejects_bad_signature_unknown_run_and_wrong_head` | TODO |

## Known trust boundaries and limits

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
