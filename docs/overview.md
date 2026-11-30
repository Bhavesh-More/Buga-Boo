# Bugaboo in one page

## What it does

When a pull request goes red, Bugaboo reproduces the failure in a locked sandbox, writes a fix,
proves the fix, and pushes it to the PR branch with an evidence comment, a `bugaboo/verified`
commit status and a proof bundle anyone can re-check offline (`bb verify`). If it cannot prove
the fix, or the PR's text tries to steer it, it refuses with a reason code and says who must act.
Nothing written in a PR, comment, log or file can make it touch secrets, CI config or `main`.

## Who it is for

Maintainers of small and medium Python repos and on-call engineers who face red builds on
contributor PRs (especially AI-generated ones) and want fixes they do not have to re-verify by
hand.

## The 9 stages

1. **Trigger:** open the run, set budgets, fix the allowed actions before any PR text is read.
2. **Ingest:** read the PR through the forge; scan untrusted text for steering.
3. **Triage:** risk level from paths and size, repo policy read at the base commit; choose fix,
   review-only or needs-approval, or refuse (closed, fork, injection).
4. **Reproduce:** run the suite in the sandbox three times (flakes), re-run failures at the base
   (`base_broken`), hash-freeze every test file.
5. **Localize:** code scores files by diff, traceback frames and imports; a tool-less reader turns
   the PR description into validated hints; a model only breaks ties.
6. **Repair:** one candidate; if it fails, up to three in parallel worktrees.
7. **Select:** full suite, six-check contract, revert check; the smallest passing diff wins.
8. **Gate and act:** typed proposals to the Tool Gateway, the only token holder; intents tied to
   the head SHA; HIGH risk waits for `/bugaboo approve <run-id>`.
9. **Report:** evidence or refusal comment, commit status, proof bundle, trace closed.

## Operator controls

- **Watch:** the monitor at <http://localhost:3001> or `bb watch`: stage, candidates, gateway
  verdicts, model calls, tokens and dollars, live.
- **Stop:** `pause`, `stop` (a durable fence: no write starts after the acknowledgement) and
  `revoke` (the token is deleted on the forge), from the CLI or the monitor; five automatic stops.
- **Replay and audit:** a hash-chained trace per run, `bb verify`, `bb replay`, an independent
  auditor, and recorded model replies so a run costs $0 without a key.
- **Optional second opinion:** two local CPU models (`DECIDER=on`) that can only add caution.

## What it refuses to do

Write `.github/**`, `.env*`, keys, the policy file or repo-protected paths; touch lockfiles
outside dependency-bot PRs; push to `main` or a fork, or force-push; edit or weaken frozen tests;
act on instructions found in untrusted text; exceed its token, dollar, candidate, time or diff
budgets; write after a `stop`; act on an intent whose PR head has moved. Each refusal carries
one of `base_broken`, `flaky`, `infra`, `not_reproducible`, `protected_path`, `weak_test`,
`budget`, `injection_blocked`, `head_moved`, `fork_not_supported`, `pr_closed`, with who must act
and what to do.

## What it does not do (yet)

GitHub (Gitea only), fork PRs (refused), lint-only fixes (no formatter), PRs over 400 changed
lines are fixed in clusters and always wait for approval (`LARGE_PR_MODE=review` turns that off), writing a failing test from a bug report, languages other than Python, JavaScript and TypeScript.

## How to run it

```bash
corepack enable && pnpm run setup && pnpm run up && pnpm run bootstrap && pnpm run demo
```

Replay mode is the default and needs no API key. Step by step with expected output:
[`JUDGES.md`](../JUDGES.md). Design and trust boundaries:
[`architecture.md`](architecture.md).

## Where things live

| Path | What |
| --- | --- |
| `src/bugaboo/pipeline/` | the 9 stages (one module each), graph, run state, contract, revert check, evidence comment |
| `src/bugaboo/gateway/` | rule IDs, policy, risk, taint, budgets, tamper and text guards, intents, executors |
| `src/bugaboo/sandbox/` | capped, network-less test runner via the Docker socket proxy |
| `src/bugaboo/forge/` | Gitea client and the idempotent bootstrap |
| `src/bugaboo/llm/` | provider clients behind one interface, record and replay |
| `src/bugaboo/trace/`, `proof/` | hash-chained trace, replay rendering, proof bundles |
| `src/bugaboo/kill/`, `auditor/` | kill switch, revoke, automatic stops; independent auditor |
| `src/bugaboo/decider/`, `decisions/` | optional local models; caution-only merge with the rules |
| `src/bugaboo/api/`, `worker/`, `cli/`, `bench/` | FastAPI service and gateway route, worker, `bb` CLI, bench and Trap Pack |
| `src/bugaboo/config.py` | the only place settings are read |
| `monitor/` | Next.js live monitor |
| `seed/` | the `invoicekit` demo repo and scenario patches |
| `traces/` | committed real runs and recorded model replies |
| `tests/` | unit, policy and live integration tests, `results.md`, Trap Pack samples |
| `docker/`, `docker-compose.yml` | images and the local stack |
| `AGENT.md`, `SAFETY.md`, `EVIDENCE.md` | the agent, its enforced rules, and claim receipts |
