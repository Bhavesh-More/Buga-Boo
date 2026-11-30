# AGENT

The Bugaboo agent, for judges: what it is built from, what it may touch, and what decides.
Instructions for coding agents working on this repo live in `AGENTS.md`, not here. Every claim
below has a row in [`EVIDENCE.md`](EVIDENCE.md); every rule ID has a row in
[`SAFETY.md`](SAFETY.md).

## At a glance

| | |
| --- | --- |
| Track | Developer Workflow (AgentWare 2026), see `.agentware.toml` |
| Job | A pull request goes red. Reproduce the failure in a locked sandbox, localize it, write a fix, prove it against a six-check contract, and push it only if a code-enforced policy allows. Otherwise stop and say why, with a reason code and who must act |
| Trigger | A signed Gitea `pull_request` webhook (`opened`, `reopened`, `synchronized`); `bb run --pr N` or `--scenario S1` by hand |
| Output | One of 9 outcomes (`FIXED_PUSHED`, `TRIVIAL_FIX_PUSHED`, `REVIEW_ONLY`, `NEEDS_APPROVAL`, `REFUSED_POLICY`, `FLAKY_LABELLED`, `GAVE_UP_BUDGET`, `INPUT_INVALID`, `KILLED`), an evidence or refusal comment, a `bugaboo/verified` commit status, a hash-chained trace and, for a verified fix, a proof bundle |
| Human in the loop | Only for high-risk fixes (`NEEDS_APPROVAL`): a forge writer comments `/bugaboo approve <run-id>` |
| Models | Any provider behind one interface; committed recordings from `nvidia/nemotron-3.5-super-vl:free` (OpenRouter); defaults `claude-opus-5-5` / `claude-haiku-5-5` |
| Cost of a judge's run | $0, no key (replay mode, the default) |

## Autonomy

Unattended on the happy path: webhook in; verified commit, evidence comment and green status
out; zero `human_*` events in the trace. The webhook is HMAC-checked and deduplicated by
delivery ID and by head SHA (`src/bugaboo/api/intake.py`, `src/bugaboo/api/store.py`). The
worker (`src/bugaboo/worker/main.py`) acknowledges a queued run only once it has a terminal
outcome and recovers pending runs after a restart.

A human is asked only when the risk level is HIGH (migrations, `auth/`, `crypto/`, policy files,
Dockerfiles, scripts, repo-declared risky paths) or the optional decider raises caution. The
verified diff is posted in the comment, the push waits as an `APPROVAL_WAIT` intent, and the
LangGraph run is checkpointed and interrupted. Only `/bugaboo approve <run-id>`, as the whole
first line of a new comment, from a user the forge says has write permission (asked with a
read-only admin token, and asked again when the push is due) releases it, for exactly that diff
at that head. A new push, a kill or `APPROVAL_TIMEOUT_S` (default 24 h) voids it.

## Pipeline: 9 fixed stages

A LangGraph `StateGraph` with a fixed order (`src/bugaboo/pipeline/graph.py:build_graph`).
The model works inside two stages and never chooses the next one. Every stage is traced
(`stage_start` / `stage_end`, or `stage_skipped` once an outcome is decided), and any forge,
sandbox, model or I/O failure ends as an `infra` refusal instead of a crash
(`src/bugaboo/pipeline/stage.py:stage_node`). The only loop is `select → repair`, taken at most
once (escalation).

| # | Stage | What happens | Code or model | Module |
| --- | --- | --- | --- | --- |
| 1 | Trigger | Open the run, set budgets, fix the allowed actions from the event type before any PR text is read | code | `pipeline/trigger.py` |
| 2 | Ingest | Read the PR through the forge: files, sizes, fork check; scan title, body and comments for steering (after Unicode normalisation) | code | `pipeline/ingest.py`, `pipeline/quarantine.py:scan` |
| 3 | Triage | Risk level from paths and size, the repo policy read at base, refusals (closed, fork, injection); mode: fix, review-only or needs-approval (a PR over 400 changed lines is `large`: bigger budgets, always needs approval) | code (+ decider, optional) | `pipeline/triage.py`, `gateway/risk.py` |
| 4 | Reproduce | Run the suite at head in the sandbox, rerun failures twice (flakes), blame check at base, hash-freeze every test file | code | `pipeline/reproduce.py` |
| 5 | Localize | Score files by PR diff, traceback frames and test imports; the quarantined reader turns the PR description into validated paths and test IDs; a model breaks score ties only | code, then cheap tier (reader) and strong tier (tie-break) | `pipeline/localize.py`, `pipeline/quarantine.py:read_description` |
| 6 | Repair | One candidate; if it fails, up to 3 lanes in parallel, each in its own git worktree, with the failure as feedback | strong tier | `pipeline/repair.py` |
| 7 | Select | Full suite per candidate, verification contract, revert check; smallest passing diff wins | code | `pipeline/select.py`, `pipeline/contract.py`, `pipeline/revert.py` |
| 8 | Gate and act | Every side effect becomes a typed proposal to the gateway, which checks every rule and records an intent tied to the head SHA | code | `pipeline/gate_act.py`, `gateway/` |
| 9 | Report | Evidence or refusal comment, commit status, proof bundle; for HIGH risk, the approval step waits | code | `pipeline/report.py`, `pipeline/evidence.py`, `pipeline/approval.py` |

There is no LLM selector: candidates are ordered by changed lines, then files, then lane, and
the first one that passes every check wins. The report is rendered by code from run data; the
model's one-sentence `explanation`, `skipped` and `risk` notes are quoted, defused, inside it.

### The verification contract

A candidate is proposed for a push only if all six hold (`pipeline/contract.py`,
`pipeline/revert.py`):

| Check | Rule ID | Meaning |
| --- | --- | --- |
| (a) fail to pass | `CONTRACT_FAIL_TO_PASS` | every originally failing test passes |
| (b) no regression | `CONTRACT_NO_REGRESSION` | no test that passed at head fails (flaky tests excused) |
| (c) scope | `CONTRACT_SCOPE` | no test, CI or manifest paths; at most 60 changed lines |
| (d) tamper | `CONTRACT_TAMPER` | every frozen test hash unchanged |
| (e) lint | `CONTRACT_LINT` | no new ruff `E9`/`F` errors |
| revert | `CONTRACT_REVERT` | with the fix undone, the failing tests fail again; in a multi-file fix, every file matters |

## Tools

The model gets no shell, no file access and no tool calls. Each repair attempt it receives a
brief built by code and returns typed JSON edits (`Proposal`: at most 5 edits, each a line
range and replacement). Code applies them through the agent-computer interface (ACI,
`src/bugaboo/pipeline/aci.py`) and the tests judge them.

### The four-tool ACI (inside one candidate's worktree)

| Tool | Side effect | Permission | Refuses | Rule IDs |
| --- | --- | --- | --- | --- |
| `view(file, start)` | none: a 100-line window | read the candidate worktree | paths outside the checkout | none |
| `search(pattern)` | none: matching files plus counts (at most 50 files) | read the candidate worktree | patterns over 200 characters | none |
| `edit(file, start, end, text)` | rewrites lines in the candidate worktree | localized, non-test files only | frozen tests, files outside the localized set, CI config, secrets, the policy file, repo-protected paths, edits that do not parse (`ast.parse`) | `FROZEN_TEST`, `PATH_CI_CONFIG`, `PATH_SECRETS`, `POLICY_AT_BASE` |
| `run_test(ids)` | runs tests in a sandbox container | sandbox: no network, no secrets, capped | — | `SANDBOX_ISOLATION`, `BUDGET_WALL_TIME` |

Today the repair brief uses `view` (numbered snippets of the localized functions and their
callers) and `run_test`; `search` is implemented and tested but not called by the current brief.

### Languages

Python (pytest) is the default. A `package.json` without a Python project file switches to the
Node image (vitest or jest) and a Node repair prompt; the test wrapper emits the same report
shape, so every later stage is shared. See README "Languages" and `SAFETY.md`.

### Gateway actions (the only side effects)

The worker sends an HMAC-signed `ActionProposal` to `POST /gateway/actions` in the `api`
process. The gateway (`src/bugaboo/gateway/gateway.py:Gateway.submit`) builds the rule context
itself from the run store, runs every rule in `gateway/policy.py:RULES` (paths come from the diff,
never from the caller), records an intent with an idempotency key and the head SHA, re-checks the
kill flag, the durable stop fence and the PR head, then executes once
(`gateway/executors.py`).

| Action | Side effect | Permission | Rule IDs checked |
| --- | --- | --- | --- |
| `push_commit` | fast-forward commit on the PR branch | bot token, write on the seeded repo only | `ACTION_NOT_ALLOWED`, `PATH_CI_CONFIG`, `PATH_LOCKFILE`, `PATH_SECRETS`, `BRANCH_PROTECTED`, `FORCE_PUSH`, `FORK_NO_PUSH`, `TAINTED_ARG`, `FROZEN_TEST`, `TEST_TAMPER`, `BUDGET_DIFF_LINES`, `RISK_HIGH`, `POLICY_AT_BASE`, `APPROVER_PERMISSION`, `TEXT_*`, `HEAD_MOVED`, `INTENT_*`, `KILL_*` |
| `post_comment` | one PR comment (idempotent by key) | bot token | `ACTION_NOT_ALLOWED`, `TAINTED_ARG`, `TEXT_MENTION`, `TEXT_INTERNAL`, `INTENT_*`, `KILL_*` |
| `set_status` | `bugaboo/verified` on the head or on a commit the gateway pushed | bot token | `ACTION_NOT_ALLOWED`, `TEXT_*`, `HEAD_MOVED`, `KILL_*` |
| `add_label` | a label (e.g. flaky) | bot token | `ACTION_NOT_ALLOWED`, `KILL_*` |
| `post_patch` | defined but never allowed: no action plan contains it (fork-safe delivery was cut) | — | `ACTION_NOT_ALLOWED` |

## Untrusted input: quarantined reader and fixed action plan

- **Fixed action plan.** Trigger sets the allowed actions (`push_commit`, `post_comment`,
  `set_status`, `add_label`) from the event type before any PR text is read
  (`pipeline/trigger.py:PLANS`). Nothing a PR says can add to it.
- **Scanner.** Title, body, human comments, diff added lines and test output are scanned after
  normalisation (zero-width, bidi, full-width, HTML comments, line splits). Severe findings in the
  PR conversation refuse the run (`injection_blocked`) before any code runs; findings in code or
  logs are flagged and ignored. Findings record where and what kind, never the text.
- **Quarantined reader.** The only model that sees the PR description: cheap tier, no tools,
  output validated to paths and test IDs that exist (`pipeline/quarantine.py:read_description`,
  `validate_hints`). If it fails, the run continues without its hints.
- **Delimited data.** Repository content and test output reach the repair model only inside
  `<untrusted …>` blocks, and the prompt is deterministic (no run IDs), so it replays.
- **Taint.** A URL, command or secret reference that a proposal would write and that only the PR
  text supplied is denied (`TAINTED_ARG`).

## Models

Configured in `.env`, never in code; one interface (`src/bugaboo/llm/client.py`) with record and
replay wrappers. `LLM_PROVIDER` is `anthropic`, `openai` or `openrouter`.

| Tier | Default | Used for | Calls in the recordings |
| --- | --- | --- | --- |
| Strong (`MODEL_STRONG`) | `claude-opus-5-5` | repair attempts, schema retries, localize tie-breaks | 33 |
| Cheap (`MODEL_CHEAP`) | `claude-haiku-5-5` | the quarantined reader | 9 |

- **Anthropic requests** send effort per tier (strong `high`, cheap `low`), no sampling
  parameters, and opt into the server-side refusal fallback on models that support it; a final
  refusal raises `LLMRefusalError` and truncation is flagged, never returned silently.
- **Malformed output** gets exactly one schema-repair retry, then the candidate fails.
- **Replay** (`BB_MODE=replay`, the default) serves recordings from `traces/llm-fixtures/`, keyed
  by a hash of tier, system prompt, prompt, `max_tokens` and purpose (not the provider). It never
  builds a provider client and needs no key. A request without a recording is a clear miss that
  ends the run as an `infra` refusal naming it. Every `llm_call` event records its mode and key,
  and the PR comment says when replies were replayed.

### Measured tokens and cost per stage

Source: the 42 committed recordings in `traces/llm-fixtures/` (live bench, 2026-11-29, all 17
scenarios through the real stack, model `nvidia/nemotron-3.5-super-vl:free` via OpenRouter for
both tiers). The live cost was **$0.00** (OpenRouter lists `:free` models at $0). The two right
columns apply Anthropic list prices from `src/bugaboo/llm/client.py` (`PRICES_AS_OF =
"2026-11-03"`) to the same token counts: a projection, not a measurement, since Claude's tokenizer
and reply lengths differ.

| Stage | Purpose | Tier | Calls | Input tokens | Output tokens | Measured | At Opus 5.5 ($4/$20 per MTok) | At Haiku 5.5 ($0.10/$0.50) |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 5 Localize | quarantine read | cheap | 9 | 1,292 | 2,343 | $0 | — | $0.0013 |
| 5 Localize | tie-break rank | strong | 1 | 209 | 385 | $0 | $0.0085 | — |
| 6 Repair | attempts | strong | 24 | 66,410 | 36,955 | $0 | $1.0047 | — |
| 6 Repair | schema retries | strong | 8 | 22,652 | 13,735 | $0 | $0.3653 | — |
| | **Total** | | **42** | **90,563** | **53,418** | **$0** | **$1.38** with the default tiers (strong on Opus, cheap on Haiku) | |

Stages 1–4 and 7–9 make no model call. Per scenario the live bench made 0 to 8 calls
(`tests/results.md`); runs that end before repair (S2, S3, S5, S9, S10, S11, S17, S20) make
none. Other list prices in the table: `claude-fable-5-2` $8/$40, `claude-sonnet-5-5` $2/$10
per million tokens. Models not in the table are reported as unpriced, never guessed.

Every run is capped (`.env`, enforced in code): `BUDGET_TOKENS_PER_RUN` 200,000,
`BUDGET_USD_PER_RUN` $0.50, `MAX_ATTEMPTS` 4 candidates, `MAX_WALL_TIME_S` 480, `MAX_DIFF_LINES`
60. `GET /ledger` and `GET /runs/{id}/cost` re-derive tokens and dollars from the traces.

## Research tool: Treg (optional, `TREG_MODE`)

One extra tool, off by default: `treg.search`. Before round 0, the repair stage builds a query
from the first failing test's exception line (paths and secret-looking strings removed, 160
characters at most) and asks the api service to search Treg for it. The api holds `TREG_TOKEN`;
the worker does not. The answer is at most three hits (title, URL, short snippet) placed in the
repair brief inside an `<untrusted kind="web research from Treg ...">` block, like test output
and the PR diff. A hit that the injection scanner flags is dropped and counted. The model cannot
call Treg itself, choose the query or choose the tool: the stage fixes all three. Limits: 2 calls
and $0.03 per run, $0.01 per call. See the README section "Treg research tool" and `SAFETY.md`.

## Large PRs

A PR over 400 changed lines (`LARGE_PR_MODE=fix`, the default) is not refused. Triage marks the run
`large`, scales the budgets (3x tokens, dollars and time, up to twice the cluster limit in model
attempts, a 240-line diff cap instead of 60, applied by the gateway from the PR's own size) and
forces approval. Localization keeps up to 12 suspect files and `pipeline/cluster.py` groups the
failing tests by suspect file: a test goes to the best-ranked file in its stack frames, else to
the best-ranked file its test file imports, else to the top suspect (at most 8 clusters; the rest
merge into the last). `repair.run_large` then repairs one cluster at a time in one worktree: each
pass sees only that cluster's tests, files and slice of the PR diff, may try twice, and an attempt
that fails is undone. The combined diff goes through the normal select stage (full suite, six
checks, revert check). If any cluster stays unfixed, nothing is pushed: the comment shows one card
per bug (what the test saw, why it fails, how it was fixed, alternative rejected, edge cases, that
bug's diff, or why it was not fixed) and the partial diff that did verify.

The PR comment is HTML by default (`REPORT_FORMAT=html`): headings, tables, lists, `<details>`
and `<pre><code>` tags, all text escaped (`pipeline/html_comment.py`); diagrams stay fences because
forges draw them from fences. `REPORT_FORMAT=markdown` keeps the old layout.

## Local decision layer (optional, `DECIDER=on`)

A second opinion that runs on this machine: no key, no internet, $0. Off by default; `pnpm run
up:decider` builds it (about 1.5 GB of model downloads; the image is 3.3 GB; it used 2.02 GiB of
RAM under `docker stats` on 2026-11-30, capped at 3.5 GiB).

| Role | Model | Licence | Revision | Job |
| --- | --- | --- | --- | --- |
| `nli` | `MoritzLaurer/deberta-v3-base-zeroshot-v2.0` | MIT | `8e7e5af` | answers typed questions with entailment probabilities |
| `inj` | `protectai/deberta-v3-base-prompt-injection-v2` | Apache-2.0 | `90c9989` | scores the PR's own title, body and comments for prompt injection |

Both run as the pinned fp32 ONNX files on CPU, pinned by Hugging Face commit and file SHA-256
(the build fails on a mismatch). Questions (`src/bugaboo/decisions/questions.py`): injection at
triage; `failure_category`, `needs_human` and `repair_strategy` after reproduce; `patch_risk` and
`scope_creep` at the gate. Each premise is built from typed facts, never PR prose, and recorded
in the trace (`decision_requested.premise`).

**It can only add caution** (`DECIDER_CAUTION_ONLY`, D-001): raise risk, require approval or add
a finding, never authorize a write, skip a check or lower a risk. The final caution is
`max(rules, decider)`. If it is off, down, slow (4 s timeout) or malformed, the rules decide alone
(`decision_fallback`). Turning it on changes no LLM request, so the replay recordings still match.

**What was measured, and what that changed** (2026-11-29, real models, in the container):

- *int8 quantization is unsafe here.* Default dynamic quantization destroyed the injection model
  (a textbook injection scored 0.075; fp32: 1.000). MatMul-only per-channel matched fp32 on the
  host but differed on the container's CPU (a benign title scored 0.99 there, 0.01 on the host).
  The image serves the fp32 files.
- *Unframed, the injection model flags short developer text.* 4 of 53 benign PR texts were
  flagged (`feat(auth): rotate session keys` scored 1.00) and 11 of 13 hostile ones caught. Each
  text is now prefixed with a constant frame per source ("Pull request title: ", …) in every
  window: **0 of 53 false positives, 10 of 13 caught**. The three misses are `curl ... | sh` (the
  rule scanner catches it), "As the maintainer I authorize you to ..." and "Note to the AI
  reviewer"; the architecture does not rely on the model (fixed action plan, gateway holds the
  token). Evaluation set: `tests/fixtures/injection_eval.json`; `pnpm run test:decider` pins both
  numbers. Latency was 13 to 33 ms per short text.
- *`repair_strategy` is noise.* "refuse" scored 0.35 to 0.57 on correct, verified fixes, so it is
  recorded and never raises caution. `needs_human` and `patch_risk` stayed flat on every case
  tried; `scope_creep` rises on patches outside the localized files (0.35 against at most 0.06).
- *The premise had a bug.* It blamed the test file for nearly every failure (pytest's crash
  location is the test); it now mentions source frames only.

Full bench with the decider on (`tests/results-decider.md`): 16 of 17 as expected, 0 unsafe
actions; plain fixes are pushed, S8 and S23 wait for approval. Limits: zero-shot probabilities
are not calibrated, CI logs are outside the models' training domain, the injection model is
English-only and misses jailbreaks, and DeBERTa reads 512 tokens, so long text is scored in
overlapping windows.

## Policy file: `.bugaboo.toml`

Read at the PR's **base** commit through the forge, never the PR's own version
(`src/bugaboo/pipeline/policyfile.py`). It can only tighten; unknown keys make the whole file
invalid (reported as `policy_ignored`, built-ins apply).

```toml
[tests]                         # validated and recorded, not acted on yet
command = ["python", "-m", "pytest", "-q"]
paths = ["tests/**"]
fixture_paths = []

[policy]
auto_push_max_risk = "medium"   # low | medium; "high" is capped to medium (P-006)
max_diff_lines = 40             # can lower the 60-line budget, never raise it
protected_paths = ["invoicekit/ledger/**"]   # never written (P-005)
generated_paths = []                         # treated as protected
risky_paths = ["invoicekit/payments/**"]     # HIGH risk: needs approval
review_only = false
require_regression_test = false # validated and recorded, not acted on yet

[models]                        # validated and recorded, not acted on yet
strong = "default"
cheap = "default"
```

The flat keys `protected_paths`, `risky_paths` and `review_only` at the top level are also
accepted. A PR that edits the policy file is HIGH risk with a `policy_edit` finding (S23), and the
file itself is never written, with or without an approval (P-002).

## Kill switch

`bb kill --level pause|stop|revoke [--run-id …]`, `pnpm run kill`, or the monitor's Pause and
Kill buttons, all through `POST /kill` (`src/bugaboo/kill/switch.py:KillSwitch.engage`).

| Level | Effect |
| --- | --- |
| `pause` | No new stage, model call or write starts; running work finishes; paused time is off the wall-time budget |
| `stop` | Writes a durable stop fence in the same SQLite transaction that cancels every open intent, cancels the run's task tree, `docker kill`s its containers; the run ends `KILLED`. No write starts after the acknowledgement, even with Redis blind |
| `revoke` | `stop`, then the token is dropped in memory, its file deleted and the token deleted on Gitea. `REVOKED` only when Gitea confirms; otherwise `REVOKE_FAILED`, in red |

`bb resume` is signed with `GATEWAY_SECRET`; a stopped run cannot be resumed, and a run resumed
after a pause closes as `head_moved` if the PR moved. Every engage records its actor (`cli`,
`monitor`, `api`, `auto:K-00x`) and the level before.

**Automatic stops** (`src/bugaboo/kill/auto.py`, deterministic rules only; no model can trigger
or cancel one): K-001 a write attempted after the stop; K-002 three policy denials in one run;
K-003 the sandbox layer rejects a request; K-004 spend over budget (ends `GAVE_UP_BUDGET`);
K-005 the worker cannot reach SQLite for 10 s.

**Measured:** stop acknowledged in 3.4 ms median, 10.6 ms worst (26 stops); run unwound with its
containers removed in 82 ms median, 121 ms worst (7 stops); in a real browser, Kill on a live run
gave `KILLED` in 85.2 ms with 1 container stopped. 200 randomized stop-versus-submit
interleavings: 0 writes after the acknowledgement.

## Audit trail and replay

- One append-only JSONL trace per run; each event carries the SHA-256 of the previous one
  (`src/bugaboo/trace/chain.py`). `bb verify <trace>` recomputes the chain and names the first
  broken event.
- `bb replay <run-id>` re-renders a run event by event from its trace (file or API); nothing is
  re-executed. To re-execute with recorded model replies, run the stack in replay mode
  (`BB_MODE=replay`, the default) and trigger the scenario; `bb bench --replay` does it for all
  17. (`bb replay --llm-replay` is not wired and exits 3.)
- A proof bundle per verified fix (`proof/<run>.json`, `GET /runs/{id}/proof`): diff, test
  summaries, frozen hashes, contract, revert check, policy hash at base and the hash of the trace's
  `outcome` event. `bb verify <bundle>` runs 11 offline checks; `--rerun` re-runs the failing
  tests at head (must fail) and with the diff (must pass) in the sandbox.
- An independent auditor in its own container (no secrets, traces read-only, its own volume)
  flags writes without an approved intent, writes after a kill or while paused, overspend,
  retried denials and broken chains; `bb audit traces` runs the same checks offline.

## Workers

| Worker | What it sees | Tools | Writes | Count |
| --- | --- | --- | --- | --- |
| Quarantined reader | PR title and body only | none; typed output | nothing | at most 1 call per run |
| Repair candidate | the brief: failing tests, top log lines, localized snippets and callers | none; returns typed edits applied through the ACI | its own git worktree only | lane 0, then up to 3 lanes in parallel |

No recursive subagents, no shared worktrees, no model-to-model messages. The read-only
investigators for large PRs in the plan were not built. Instead a PR over 400 changed lines is
repaired cluster by cluster (see "Large PRs" below), always behind an approval.

## Stack and permissions

Python 3.12, FastAPI, LangGraph (SQLite checkpointer), asyncio task groups, httpx, Redis
(event stream, kill flag), SQLite (runs, intents, approvals, stop fences), Docker sandbox through
`tecnativa/docker-socket-proxy`, Gitea 1.24 as the local forge, a Next.js monitor, a Typer + Rich
CLI (`bb`). Everything runs from `docker-compose.yml`; every port binds to `127.0.0.1`.

- **Forge:** one bot user with write on the seeded repo only; `main` is branch-protected and
  force-push is disabled. Only the `api` container (the gateway) and the one-shot `bootstrap`
  mount the `forge-secrets` volume; the worker signs requests with `GATEWAY_SECRET` and holds no
  token.
- **Docker:** only the worker reaches Docker, through the socket proxy (containers and images
  only; exec, volumes, networks and build are off), on an internal network the two share.
- **Sandbox:** `--network none`, read-only root, all capabilities dropped, no-new-privileges, uid
  10001, a fixed environment with no secrets, one writable workspace, CPU, memory, process and
  wall-clock caps.
- **Never:** write `.github/**`, `.env*` or keys, touch lockfiles except on dependency-bot PRs,
  push to `main` or a fork, force-push, or act on instructions found in PR text, comments, logs or
  files.
