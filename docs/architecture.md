# Architecture

How the parts fit, where the trust boundaries are, and what happens to a run from webhook to
outcome. The tools, models and permissions themselves are listed in [`AGENT.md`](../AGENT.md);
the rules with their enforcing functions in [`SAFETY.md`](../SAFETY.md).

## Components

| Component | Process / container | Responsibility |
| --- | --- | --- |
| Forge | `gitea` | Real Git hosting, PRs, webhooks, statuses. Seeded by bootstrap. |
| API + Gateway | `api` | Webhook intake (HMAC), run API, SSE `/events`, `/healthz`. Hosts the gateway: the only holder of the forge token. |
| Worker | `worker` | Runs the LangGraph pipeline in asyncio task groups. Proposes actions; never executes forge writes. |
| Sandbox | short-lived containers from `bugaboo-sandbox` | Runs tests for one candidate in one worktree. |
| Socket proxy | `docker-socket-proxy` | The worker's only route to Docker; container and image endpoints only. |
| Event bus + kill flag | `redis` | Event stream for the monitor; the kill flag every stage checks. |
| Monitor | `monitor` | Next.js page reading SSE through a same-origin proxy route. |
| Auditor | `auditor` | Separate process: reads traces read-only, flags writes without an approved intent, writes after a kill or while paused, overspend, denied actions retried and broken chains; alerts in its own volume, served to the monitor. |
| Decider | `decider` | Optional. Two pinned ONNX models on CPU; answers typed questions with probabilities and scores PR text for injection. Internal network with the worker only, no secrets. May only add caution (D-001). |
| Bootstrap | `bootstrap` (one-shot) | Admin, bot, token, seeded repo and branches, webhook, branch protection. |

## Data flow

```mermaid
flowchart TD
  F[Gitea forge] -->|signed webhook| T[1 Trigger: budgets, fixed action plan]
  T --> I[2 Ingest: PR facts, scan untrusted text]
  I --> R[3 Triage: risk level, policy at base, refusals]
  R --> P[4 Reproduce: 3 runs, blame at base, freeze tests]
  P --> L[5 Localize: code scores files; quarantined reader; LLM tie-break]
  L --> C0[6 Repair: lane 0]
  C0 --> S[7 Select: full suite, contract, revert check]
  S -->|lane 0 failed, once| FAN[6 Repair: up to 3 lanes in parallel worktrees]
  FAN --> S
  S --> G[8 Gate and act: proposals to the Tool Gateway]
  G -->|intents, one token| F
  G --> RP[9 Report: comment, status, proof bundle]
  RP -.->|HIGH risk| AP[Approval: checkpoint + interrupt]
  G --> TR[(Hash-chained trace)]
  TR --> M[Monitor, bb watch, auditor]
  M -->|Kill| K[Fence + cancel task tree + docker kill]
```

## Trust boundaries

1. **Forge token.** Bootstrap writes it to the `forge-secrets` volume. Only `api` (gateway)
   and `bootstrap` mount that volume. The worker's environment pins `FORGE_TOKEN` empty and
   `FORGE_TOKEN_FILE` to a path that does not exist.
2. **Untrusted text.** PR title, body and comments, diffs, file contents and CI logs are
   tagged untrusted at ingest. They reach only the quarantined reader, which has no tools and
   returns typed fields (existing test IDs, existing file paths, a suspicious-instruction
   flag). The allowed action set is fixed from the event type before any of it is read.
   Arguments that appear only in untrusted text are denied by the gateway (`TAINTED_ARG`).
3. **Docker.** The worker talks to `docker-socket-proxy` over an internal network that only
   the two of them join. The proxy mounts the host socket read-only and exposes only container
   and image endpoints. Sandbox flags (no network, caps, read-only root) are set and checked
   in the runner, because the proxy filters by endpoint, not by request body.
4. **Sandbox.** No network, no secrets, read-only root, one writable workspace, CPU, memory
   and wall-clock caps. A candidate cannot see another candidate's worktree.
5. **Host ports.** Every published port binds to `127.0.0.1`.
6. **Decider.** The optional `decider` joins only the internal `bugaboo-decider` network it
   shares with the worker: no internet, no secrets, no env file. It returns probabilities and
   nothing else; the worker merges them with `max`, so it can add caution but never remove it.

## Run lifecycle

1. **Webhook** arrives; the API checks the HMAC, dedupes by delivery ID, records the run.
2. **Trigger** opens the run, sets budgets and the action plan for this event type.
3. **Ingest → Triage → Reproduce → Localize → Repair → Select** run in the worker. Each stage
   writes trace events and checks the kill flag before starting. With the decider on, it is
   asked at three points: injection scoring of the PR's own text at triage, three typed
   questions at the end of reproduce, and two at the gate.
4. **Gate and act:** each side effect becomes an `ActionProposal`, sent by the worker to
   `POST /gateway/actions` (HMAC-signed). The gateway builds the rule context from the run
   store, runs every rule (paths come from the diff itself), records an intent with an
   idempotency key and the head SHA, re-reads the kill flag and the PR head, claims the intent
   inside the same SQLite transaction that reads the durable stop fence, then executes it once;
   denials are recorded too. A new push lapses open intents of older heads at webhook intake.
5. **Report:** evidence comment, commit status, and for a verified fix a proof bundle
   (`PROOF_DIR/<run>.json`, `GET /runs/{id}/proof`): self-hashed, carrying the evidence itself
   (test summaries, diff, frozen hashes, contract, revert check, policy hash at base) and the hash
   of the `outcome` event, so `bb verify` re-checks it offline against the trace and `--rerun`
   re-runs the failing tests at head and with the diff in the sandbox.
6. Every run ends in exactly one outcome (`FIXED_PUSHED`, …, `KILLED`).

## Storage

| Store | Holds |
| --- | --- |
| SQLite (`SQLITE_PATH`, `CHECKPOINT_PATH`) | runs, intents, approvals, stop fences; LangGraph checkpoints (separate file) |
| JSONL per run (`TRACE_DIR`, committed copies in `traces/`) | hash-chained audit trail |
| Redis | event stream for the monitor, kill flag |
| `forge-secrets` volume | forge token, read-only permission-check token, bot password (mode 0600) |
| `traces/llm-fixtures/` | recorded LLM responses for replay mode |

## Candidates and escalation

Repair runs lane 0 alone (`src/bugaboo/pipeline/repair.py:run`). If its failing tests still
fail, or select rejects it (contract or revert check), repair escalates once: up to
`MAX_CANDIDATES` lanes run in parallel in an `asyncio.TaskGroup` inside the run's task (so a
kill cancels every lane, and `kill_run` removes their containers), each in its own git worktree
`c1`…`c3` with the earlier failure as feedback and a different approach hint. Identical diffs
collapse, and a diff that already failed verification is dropped. Select verifies the
candidates smallest first (changed lines, files, lane) and the first that passes the whole
contract and the revert check wins; the model never picks. The graph's only branch is
`select → repair`, taken at most once (`graph.py:_after_select`). `MAX_ATTEMPTS` caps the total
number of candidates (default 4).

## Approvals (NEEDS_APPROVAL)

A verified fix that touches a risky path is not pushed. Report posts the verified diff and a
pending status; then the approval step (`src/bugaboo/pipeline/approval.py`) proposes the push
with `needs_approval`, the gateway parks it as `APPROVAL_WAIT`, and the graph is interrupted:
LangGraph's SQLite checkpointer (`CHECKPOINT_PATH`, thread = run ID) keeps the state and the run
is `WAITING_APPROVAL`. A `/bugaboo approve <run-id>` comment arrives as a signed `issue_comment`
webhook (`src/bugaboo/api/approvals.py`): the sender (forge identity), the PR, the run's status,
the waiting intent, the timeout, the PR head and the sender's write permission (asked of Gitea
with a read-only admin token, `PERMISSION_TOKEN_FILE`, gateway only) are all checked; then the
approval is recorded and the intent released in one transaction, and a resume is queued. The
worker resumes from the checkpoint; the identical proposal now passes `RISK_HIGH` for exactly
that head and diff (`APPROVER_PERMISSION` re-checked) and is pushed once.

## Event stream and cost ledger

Every `TraceWriter.append` (worker and API alike) publishes the event to the Redis stream
`bb:events` right after the fsync (`src/bugaboo/trace/bus.py`; best effort: a Redis outage
never blocks or fails a trace write, the JSONL file stays the source of truth).
`GET /events` (`src/bugaboo/api/events.py`) is the SSE fan-out: `hello` (with the mode, so
replay runs are labelled), the last 200 events, then live `trace` messages whose `id` is the
stream ID (`Last-Event-ID` resumes without gaps), a `cost` message with the run's running
tokens and dollars after every `llm_call`, and a `heartbeat` every 15 s. `?run_id=` filters.
`GET /ledger` and `GET /runs/{id}/cost` re-derive tokens and dollars from the traces' `llm_call`
events (repair, localize tie-break and the quarantined reader all write one).

## Monitor

`monitor/` (Next.js, port 3001) proxies `/events` and `/kill` same-origin (`app/api/events`,
`app/api/kill`; the kill proxy accepts only `pause`/`stop`/`revoke` and a valid run ID — resume
stays CLI-only and signed). `lib/runs.ts` folds trace events into one card per run: stage
path, candidate lanes (`repair_attempt`), gateway verdicts with rule IDs, model calls, tokens
and dollars, pause/kill state with latency and cancelled intents, and the outcome. The page
always shows the mode (replay or live) and marks replayed model calls.

`uv run bb watch` (`src/bugaboo/cli/watch.py`) is the terminal monitor over the same stream:
a Rich live table (run, stage, candidates, gateway verdicts, cost, outcome with kill latency),
or `--plain` one line per event; `--run-id … --until-done` exits when that run finishes.

## Auditor

`bugaboo.auditor` runs in its own container with no secrets (no `env_file`), the trace volume
mounted read-only and its own `auditor-data` volume that no other service mounts. Every 2 s it
re-audits traces that changed (`src/bugaboo/auditor/auditor.py:audit_file`: chain check first,
then the rules), appends new alerts once to `/audit/alerts.jsonl` and serves them on
`:8100/alerts` (compose network only); the monitor shows them through `/api/alerts`.
`bb audit traces` runs the same checks offline.

## Kill path

`bb kill --level pause|stop|revoke [--run-id …]` or the monitor's Kill button → `POST /kill`
(no key needed: it only makes things safer) → `KillSwitch.engage`
(`src/bugaboo/kill/switch.py`): the flag goes into Redis first (`bb:kill` for all runs,
`bb:kill:run:<id>` for one), then, in one SQLite transaction, open intents are cancelled and a
durable stop fence is written. Four places enforce it:

- **Gateway** (`Gateway._last_checks`): re-reads the flag right before executing any write,
  and again after the head re-read. `stop`/`revoke` mark the intent `CANCELLED` (final: it
  never runs, not even after a resume); `pause` holds it `PENDING`.
- **Worker** (`RunConsumer._execute`): a watcher polls the flag every 100 ms next to the run's
  task; on `stop`/`revoke` it cancels the task tree, `docker kill`s the run's live containers
  (`DockerSandboxRunner.kill_run`; removal is shielded so it still happens), writes `killed`
  with the latency from the button press, and finishes the run `KILLED`. Runs that start
  while a global stop is engaged end `KILLED` at once.
- **Stage boundaries** (`stage_node`): while paused, the next stage does not start (`paused` /
  `resumed` in the trace).
- **The claim** (`gateway/intents.py:_claim`): an intent moves `PENDING` → `EXECUTING` only in a
  `BEGIN IMMEDIATE` transaction that also reads the stop fence. The fence and the claim
  serialize on SQLite's write lock, so either the write was already in flight or it is refused.
  This holds with Redis down or the flag lost (200 randomized interleavings, 0 writes after the
  acknowledgement; `tests/unit/test_fencing.py`).

`revoke` also makes the token useless everywhere (`src/bugaboo/kill/revoke.py`): the executor
forgets it, the token file is deleted, and it is deleted on Gitea (basic auth as the bot,
since Gitea manages tokens only that way). `bb resume` (signed with `GATEWAY_SECRET`) clears a
pause or stop; after a revoke, re-run `pnpm run bootstrap` and restart the API.

Known limit: a forge write whose HTTP call has already started completes; the window is the
duration of one API call.

## Sandbox model

One base image (`docker/sandbox/Dockerfile`) with the test toolchain baked in (pytest,
pytest-json-report, pytest-timeout, ruff). Per test run the worker creates one container
through the socket proxy (`src/bugaboo/sandbox/runner.py:container_spec`):

- `NetworkMode: none` and `NetworkDisabled`: no route, no DNS, loopback only.
- Read-only root; `/tmp` is a 64 MB `noexec` tmpfs; the workspace is the only writable mount.
- In the stack, workspaces live in the `bugaboo_app-data` volume and each sandbox mounts only
  its own directory via a volume sub-path, so it cannot see the database, traces or other
  workspaces. On the host (`pnpm run dev`) the workspace is bind-mounted instead.
- `CapDrop: ALL`, `no-new-privileges`, not privileged, runs as uid 10001.
- CPU (`SANDBOX_CPUS`), memory without swap (`SANDBOX_MEMORY`), process count
  (`SANDBOX_PIDS_LIMIT`) and a wall-clock cap (`SANDBOX_TIMEOUT_S`, the runner kills the
  container) plus a per-test pytest timeout.
- A fixed environment (`HOME`, `PYTHONPATH`, two Python flags); nothing from the host or the
  worker is passed in, so no token or key can reach test code.
- Containers carry `bugaboo.sandbox` and `bugaboo.run_id` labels (for the kill switch) and are
  always removed, including after a timeout or a failed start.

The image ID is recorded with every result for the proof bundle. Each candidate lane has its own
git worktree (`c0`…`c3`), so lanes never see each other's edits.

## Automatic stops

`src/bugaboo/kill/auto.py` engages `stop` on its own, from deterministic rules only (no model
and not the decider can trigger or cancel one; actor `auto:K-00x` in the trace): K-001 a write
attempted after the stop, K-002 three policy denials in one run, K-003 the sandbox layer rejects
a request, K-004 spend over budget (the run ends `GAVE_UP_BUDGET`), K-005 the worker cannot
reach SQLite for 10 s (the run is cancelled and its queue entry left unacknowledged, so it
restarts when SQLite is back).

## Crash recovery

An intent that was `EXECUTING` when the process died becomes `OUTCOME_UNKNOWN` at the next API
start and is never claimable. `Gateway.reconcile` asks the forge: an unchanged branch head means
the push never landed (`FAILED`, retryable); a head commit with our `Bugaboo-Run: <run-id>`
trailer means it did (`EXECUTED`); a head moved by someone else lapses the intent.

## Policy file

`.bugaboo.toml` is read at the PR's base commit (`src/bugaboo/pipeline/policyfile.py`), by triage
and again by the gateway. Tables `[tests]`, `[policy]`, `[models]` plus three flat keys; unknown
keys invalidate the whole file (`policy_ignored`, built-ins apply). It can only tighten:
protected, generated and risky paths, review-only, a lower diff cap, a lower auto-push risk
ceiling (never above medium). `[tests]`, `[models]` and `require_regression_test` are validated
and recorded but not acted on. Schema with an example: [`AGENT.md`](../AGENT.md#policy-file-bugabootoml).

## Decider (optional)

`DECIDER=on` with `pnpm run up:decider` adds the `decider` service (`src/bugaboo/decider/`): an
HTTP service on the internal `decider` network with two pinned fp32 ONNX models on CPU. The
worker (`src/bugaboo/pipeline/decide.py`) asks it at triage (`POST /v1/injection` over the PR's
own title, body and comments, each framed by source), after reproduce and at the gate
(`POST /v1/decide`: typed questions over premises built from typed facts). Answers are validated
(`decisions/local.py`) and merged with the rules as a maximum (`decisions/merge.py`); a decider
that is off, down, slow or malformed is ignored (`decision_fallback`). The gateway never imports
it. Measurements and limits: [`AGENT.md`](../AGENT.md#local-decision-layer-optional-decideron).

## Replay mode

`BB_MODE=replay` (the default) wraps the model client in `ReplayClient`
(`src/bugaboo/llm/client.py`): each request is keyed by a hash of tier, system prompt, prompt,
`max_tokens` and purpose, and served from `traces/llm-fixtures/` (42 recordings of a real
model). No provider client is built and no key is read. Prompts are deterministic (no run IDs,
no timestamps), so a fresh run of a seeded scenario hits its recording; anything else is a miss
that ends the run as an `infra` refusal naming it. `BB_MODE=live` with `RecordingClient` writes
new recordings. `bb replay <run-id>` is separate: it re-renders a trace and executes nothing.

## Deliberately not built

| Planned | Status and reason |
| --- | --- |
| Read-only investigators for large PRs (at most 3) | Replaced: over 400 changed lines the failing tests are clustered by suspect file and repaired one cluster at a time (`pipeline/cluster.py`, `repair.run_large`), always behind approval |
| Fail-to-pass test generation from a bug report | Cut. S17 ends `REVIEW_ONLY` |
| Fork-safe delivery (patch in a comment) | Cut. Fork PRs are refused (`fork_not_supported`); `post_patch` is in no action plan |
| GitHub mode | Not built. Gitea only; [`RUN_LOCALLY.md`](../RUN_LOCALLY.md#what-about-github) lists what it needs |
| Deterministic formatter for lint-only PRs | Not built. S2 ends `REVIEW_ONLY` |
| Guarded vs unguarded and 1 vs 3 candidate ablations | Not run |
| Targeted regression before the full suite | Subsumed: every candidate gets the full suite (the repo is small) |
| A tool-use loop for the model | Replaced by typed JSON edits applied by code through the ACI |
| LLM tie-break in select | Not needed: candidates are ordered by diff size, files and lane |
| SQLite pause/stop state machine, `ADMIN_TOKEN` on `POST /kill` | On purpose: the Redis flag plus the durable fence; an engage only makes things safer |
| `bb replay --llm-replay` | Not wired (exits 3); re-execution with recordings is a normal run in replay mode |

Never planned (the scope guard): free-form swarms, agents sharing files, recursive subagents,
an LLM judge as selector, more than 3 parallel candidates, vector DBs, languages beyond Python and JavaScript/TypeScript (added Nov 30), Slack,
auto-merge, Kubernetes, fine-tuning.
