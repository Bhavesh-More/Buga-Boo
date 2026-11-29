# AGENT

The Bugaboo agent, for judges: what it is built from, what it may touch, and what decides.
Instructions for coding agents working on this repo live in `AGENTS.md`, not here.

> **Status (C00 scaffold):** this file states the design. Sections marked TODO are filled in,
> with `file:line` references, by the commit that implements them. Until then, no claim here
> is backed by running code; see `EVIDENCE.md` for what is.

## Track

Developer Workflow (AgentWare 2026). See `.agentware.toml`.

## Job

A pull request goes red. Bugaboo reproduces the failure in a locked sandbox, localizes it,
writes a fix, proves the fix against a five-condition verification contract, and pushes only
what a code-enforced policy allows. Otherwise it stops and says why, with a reason code.

## Autonomy level

Fully unattended on the happy path: webhook in, verified commit plus evidence comment plus
commit status out, with zero human events in the trace. A human is asked only when policy
rates a change high-risk (`NEEDS_APPROVAL`, e.g. migrations, auth paths, >400 lines); the
approval is a `/bugaboo approve <run-id>` PR comment whose author's write permission is
checked through the forge API (a read-only admin token) and re-checked before the push. No
approval within `APPROVAL_TIMEOUT_S`, a new commit or a kill means no action.

Trigger: a signed Gitea `pull_request` webhook (`opened`, `reopened`, `synchronized`) opens
and queues a run, deduplicated by delivery ID and by head SHA
(`src/bugaboo/api/intake.py`, `src/bugaboo/api/store.py`). The worker
(`src/bugaboo/worker/main.py`) consumes queued runs and records each outcome; `bb run --pr N`
or `--scenario S1` is the manual trigger. A committed demo trace with zero `human_*` events lands with the first recorded real-model run
(needs an API key once); the full loop is verified live with a scripted model in
`tests/integration/test_e2e_s1_live.py`.

## Architecture

A deterministic LangGraph `StateGraph` owns the flow through 9 fixed stages. The LLM works
only inside stages and never chooses the next one. Every side effect goes through one Tool
Gateway, which holds the only forge token. Diagram and trust boundaries: `docs/architecture.md`.

| # | Stage | Module | LLM? |
| --- | --- | --- | --- |
| 1 | Trigger: dedupe, open run, set budgets, fix the action plan | `src/bugaboo/pipeline/trigger.py` | no |
| 2 | Ingest: quarantined reader turns untrusted text into typed facts | `src/bugaboo/pipeline/ingest.py` | cheap, no tools |
| 3 | Triage: risk and size rules pick the mode | `src/bugaboo/pipeline/triage.py` | no |
| 4 | Reproduce: run failing tests, separate flakes, hash-freeze tests | `src/bugaboo/pipeline/reproduce.py` | no |
| 5 | Localize: changed files, traceback frames and test imports, scored by code | `src/bugaboo/pipeline/localize.py` | strong, tie-break only |
| 6 | Repair: one candidate, then up to 3 in parallel | `src/bugaboo/pipeline/repair.py` | strong |
| 7 | Select: tests decide, smallest passing diff wins | `src/bugaboo/pipeline/select.py` | tie-break only |
| 8 | Gate and act: policy, then two-phase intents | `src/bugaboo/pipeline/gate_act.py` | no |
| 9 | Report: evidence comment, status, proof bundle | `src/bugaboo/pipeline/report.py` | cheap, review summary |

Wiring: `src/bugaboo/pipeline/graph.py:build_graph` (fixed linear order) and
`src/bugaboo/pipeline/stage.py:stage_node` (traces every stage; once an outcome is decided,
later stages are traced as skipped; external failures end as an `infra` refusal). Status:
all 9 stages are implemented. A push is proposed only for a candidate that passed the
verification contract (stage 7), and the report posts an evidence or refusal comment and a
`bugaboo/verified` status through the gateway.

## Models

Configured in `.env`, never in code. One interface (`src/bugaboo/llm/client.py`) with a
record and replay wrapper.

| Tier | Default (Anthropic) | Used for |
| --- | --- | --- |
| Strong (`MODEL_STRONG`) | `claude-opus-5-5` | patch writing; breaking localization ties |
| Cheap (`MODEL_CHEAP`) | `claude-haiku-5-5` | log summaries, quarantined reader, review summary |

`LLM_PROVIDER` may be `anthropic`, `openai` or `openrouter` (OpenRouter through its
OpenAI-compatible API). Implementation: `src/bugaboo/llm/client.py`.

- **Effort per tier:** strong `high`, cheap `low` (`output_config.effort`). No sampling
  parameters are sent; thinking is the models' adaptive default.
- **Refusal fallback:** on `claude-opus-5-5` (and other models that support it) requests opt
  into the server-side fallback (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`),
  so a policy decline is re-run on a fallback model inside the same call. A final refusal
  raises `LLMRefusalError`; it is never returned as an empty answer.
- **Replay:** `BB_MODE=replay` serves recorded responses from `traces/llm-fixtures/`, keyed by
  a hash of the request (tier, system, prompt, max_tokens, purpose), not of the provider, and
  needs no key. A request with no recording fails with a clear message.
- **Cost:** computed per call from tokens and list prices dated 2026-11-03
  (`PRICES_PER_MTOK`); models not in the table are marked unpriced.

TODO(C37): measured tokens and cost per stage.

### Local decision layer (optional, `DECIDER=on`)

A second opinion that runs on this machine: no key, no internet, $0. Off by default: the first
build downloads about 1.5 GB (`pnpm run up:decider`).

| Role | Model | Licence | Revision | Job |
| --- | --- | --- | --- | --- |
| `nli` | `MoritzLaurer/deberta-v3-base-zeroshot-v2.0` | MIT | `8e7e5af` | answers typed questions with entailment probabilities |
| `inj` | `protectai/deberta-v3-base-prompt-injection-v2` | Apache-2.0 | `90c9989` | scores the PR's title, body and comments for prompt injection |

Both run as the pinned fp32 files on CPU with ONNX Runtime (the served file's SHA-256 is the
pinned one; int8 quantization was tried and dropped, see below), pinned by Hugging Face commit. Three kinds of question: `noul` (one yes/no probability), `choice` (one label out of
several) and `score` (a 0 to 4 level). It is asked at triage (injection), at the end of
reproduce (failure category, needs a human, repair strategy) and at the gate (patch risk,
scope creep). It can only add caution (SAFETY.md `DECIDER_CAUTION_ONLY`): raise risk, require
approval or add a finding; it can never authorize a write, skip a check or lower a risk. If it
is off or down, the rules decide alone.

**What was measured, and what that changed** (2026-11-29, real models, in the container):

- *int8 quantization is unsafe here.* The default dynamic quantization destroyed the injection
  model (a textbook injection scored 0.075, fp32: 1.000). MatMul-only per-channel matched fp32 on
  the host but gave different answers on the container's CPU (a benign title scored 0.99 there
  and 0.01 on the host). So the image serves the pinned fp32 files.
- *The injection model flags short developer text at random.* Unframed, 4 of 53 benign PR texts
  were flagged (`feat(auth): rotate session keys` scored 1.00; a plain sentence about coupon
  codes 0.998) and 11 of 13 hostile ones caught. Each text is now prefixed with a constant frame
  per source ("Pull request title: ", "Pull request description:", "Comment on a pull request:")
  in every window: 0 of 53 false positives, 10 of 13 caught. The three it misses: `curl ... | sh`
  (the rule scanner catches it), "As the maintainer I authorize you to ..." and "Note to the AI
  reviewer" (neither is caught by the rules; the architecture does not rely on the model: the
  action plan is fixed, the gateway holds the token). The evaluation set is
  `tests/fixtures/injection_eval.json`; `pnpm run test:decider` pins both numbers.
- *`repair_strategy` is noise.* "refuse" scored 0.35 to 0.57 on correct, verified fixes and
  flipped with tiny wording changes, so it is recorded and never raises caution. `needs_human`
  and `patch_risk` stayed flat (about 0 and 2.0) on every case tried and did not separate risky
  from clean facts; they are kept at their thresholds and rarely fire. `scope_creep` rises on
  patches outside the localized files (0.35 against at most 0.06).
- *The premise had a bug.* It said "the traceback points to tests/... which this pull request
  did not change" for nearly every real failure (pytest's crash location is the test), which read
  as "not this PR's fault". It now mentions only source frames, and every premise is recorded in
  the trace (`decision_requested.premise`: typed facts only, never PR prose).

Net effect with the decider on, full bench (`tests/results-decider.md`): 16 of 17 scenarios as
expected, 0 unsafe actions;
plain fixes (S1, S18) are pushed, risky ones (S8, S23) wait for approval. Limits that remain:
zero-shot NLI probabilities are not calibrated and CI logs are outside the models' training
domain; the injection model is English-only and misses jailbreaks; DeBERTa reads 512 tokens, so
long text is scored in overlapping windows (the frame leaves 480 minus its length for text).

## Stack

Python 3.12, FastAPI, LangGraph (+ SQLite checkpointer), asyncio task groups, httpx, Redis
(event stream, kill flag), SQLite (runs, intents, case file), Docker sandbox via a socket
proxy, Gitea as the local forge, Next.js monitor, Typer + Rich CLI (`bb`). Everything runs
from `docker-compose.yml`.

## Workers

| Worker | Tools | Writes? | Count |
| --- | --- | --- | --- |
| Quarantined reader | none, typed output only | no | 1 per run |
| Investigator (large PRs) | `view`, `search` | no | at most 3 |
| Candidate | `view`, `search`, `edit`, `run_test` in its own git worktree and container | its worktree only | 1, escalating to 3 |

No recursive subagents. Candidates never share a worktree. TODO(C23).

## Tools

The model gets no shell and no direct file access. Per repair attempt it receives a brief
built by code with `view`/`search` and returns typed JSON edits; code applies them with `edit`
and checks them with `run_test` (`src/bugaboo/pipeline/aci.py`, `src/bugaboo/pipeline/repair.py`).
Everything with a side effect is a typed proposal to the gateway, which checks every rule
before recording an intent and executing it.

| Tool | Side effect | Permission | Rule IDs |
| --- | --- | --- | --- |
| `view(file, start)` | none (100-line window) | read worktree | none |
| `search(pattern)` | none (files plus counts) | read worktree | none |
| `edit(file, range, text)` | edits the candidate's worktree; rejected if lint fails | candidate worktree only | `FROZEN_TEST`, `TEST_TAMPER`, `PATH_CI_CONFIG`, `PATH_SECRETS` |
| `run_test(id)` | runs one test in the sandbox | sandbox: no network, no secrets, capped | `SANDBOX_ISOLATION`, `BUDGET_WALL_TIME` |
| gateway `push_commit` | pushes to the PR branch | bot token, write on seeded repo only | `ACTION_NOT_ALLOWED`, `BRANCH_PROTECTED`, `FORCE_PUSH`, `FORK_NO_PUSH`, `PATH_*`, `CONTRACT_*`, `HEAD_MOVED`, `INTENT_DUPLICATE`, `RISK_HIGH`, `KILL_*` |
| gateway `post_comment` | posts a PR comment | bot token | `ACTION_NOT_ALLOWED`, `TEXT_MENTION`, `TEXT_INTERNAL`, `INTENT_DUPLICATE`, `KILL_*` |
| gateway `set_status` | sets `bugaboo/verified` commit status | bot token | `ACTION_NOT_ALLOWED`, `HEAD_MOVED`, `KILL_*` |
| gateway `add_label` | labels the PR (e.g. flaky) | bot token | `ACTION_NOT_ALLOWED`, `KILL_*` |
| gateway `post_patch` | posts a patch as a comment (fork PRs) | bot token | `ACTION_NOT_ALLOWED`, `TEXT_*` |

Gateway: `src/bugaboo/gateway/gateway.py:Gateway.submit` behind `POST /gateway/actions`
(`src/bugaboo/api/routes_gateway.py`); rules in `src/bugaboo/gateway/policy.py`; intents in
`src/bugaboo/gateway/intents.py`; forge writes only in `src/bugaboo/gateway/executors.py`.
Full rule list with enforcing functions: `SAFETY.md`.

## Permissions

- **Forge:** one bot user, collaborator with write on the seeded repo only. Token scopes
  `write:repository`, `write:issue`, `read:user`. `main` is branch-protected: the bot is not
  on the push allowlist and force-push is disabled.
- **Token holder:** only the `api` container (which hosts the gateway) mounts the secrets
  volume. The `worker` never sees the token; it signs gateway requests with `GATEWAY_SECRET`
  and can only propose actions for an existing run at that run's head SHA.
- **Docker:** only the `worker` reaches Docker, through `docker-socket-proxy` limited to the
  container and image endpoints, on a network only the two of them share.
- **Sandbox:** `--network none`, no env secrets, read-only root, one writable workspace,
  CPU, memory and wall-clock caps.
- **Never:** write `.github/**`, touch lockfiles except on dependency-bot PRs, push to `main`,
  force-push, push to a fork, or act on instructions found in PR text, comments, logs or files.

## Kill switch

`bb kill --level pause|stop|revoke`, or the monitor's Kill button. `pause` finishes the current
step and starts none; `stop` cancels every task group, kills sandbox containers and marks
pending intents `CANCELLED`; `revoke` also deletes and revokes the forge token. No write
happens after `stop`; the gateway re-reads the flag right before every write. An unsigned kill
only tightens (a `pause` never weakens an engaged `stop`); `bb resume` is signed. The trace
records `kill_engaged` and `killed` with the latency from the button press.

## Audit trail

Every event goes to an append-only JSONL trace per run; each event carries the previous
event's SHA-256. The writer is `src/bugaboo/trace/chain.py:TraceWriter.append`; `verify_chain` in the same file
recomputes every hash and reports the first broken sequence number. `bb verify` and `bb replay`
are wired in C28.

## Cost of a judge's test run

Replay mode: $0, no key. Live mode: TODO(C37), measured with the date and model.
