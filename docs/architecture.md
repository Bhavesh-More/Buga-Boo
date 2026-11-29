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
  F[Gitea forge] -->|webhook| T[1 Trigger: fixed action plan]
  T --> Q[2 Quarantined reader: typed facts only]
  Q --> R[3 Triage]
  R --> P[4 Reproduce + freeze tests]
  P --> L[5 Localize: diff + stack frames, LLM narrows]
  L -->|large PR| I[Investigators x<=3, read-only]
  I --> CF[(Case file)]
  L --> C1[Candidate 1]
  C1 -->|fails| FAN{{3 lanes in parallel, own worktrees}}
  C1 --> S[6 Prune and select: tests decide]
  FAN --> S
  CF -.-> C1
  CF -.-> FAN
  S --> G[7 Gateway: policy, taint, frozen tests, budgets]
  G -->|intents| F
  G --> TR[(Hash-chained trace)]
  TR --> M[Live monitor]
  M -->|Kill| K[Cancel task group, void intents]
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
   idempotency key and the head SHA, then executes it once; denials are recorded too. Head-SHA
   lapse on a new push and execute-time re-checks land in C17.
5. **Report:** evidence comment, commit status, and for a verified fix a proof bundle
   (`PROOF_DIR/<run>.json`, `GET /runs/{id}/proof`): self-hashed, carrying the evidence itself
   (test summaries, diff, frozen hashes, contract, revert check, policy hash at base) and the hash
   of the `outcome` event, so `bb verify` re-checks it offline against the trace and `--rerun`
   re-runs the failing tests at head and with the diff in the sandbox.
6. Every run ends in exactly one outcome (`FIXED_PUSHED`, …, `KILLED`).

## Storage

| Store | Holds |
| --- | --- |
| SQLite (`SQLITE_PATH`, `CHECKPOINT_PATH`) | runs, intents, approvals; LangGraph checkpoints (separate file) |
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
`bb:kill:run:<id>` for one), then open intents are voided. Three places enforce it:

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
