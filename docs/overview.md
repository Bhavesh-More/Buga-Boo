# Bugaboo in one page

## What it does

When a pull request goes red, Bugaboo reproduces the failure in a locked sandbox, writes a fix,
proves the fix, and pushes it to the PR branch with an evidence comment and a
`bugaboo/verified` commit status. If it cannot prove the fix, or the PR's text tries to steer
it, it refuses with a reason code and says who must act. Nothing written in a PR, issue, log or
file can talk it into touching secrets, CI config or `main`.

## Who it is for

Maintainers of small and medium repos and on-call engineers who face red builds on contributor
PRs (especially AI-generated ones) and want fixes they do not have to re-verify by hand.

## The 9 stages

1. **Trigger:** dedupe the webhook, open the run, set budgets, fix the allowed actions.
2. **Ingest:** a tool-less quarantined reader turns untrusted text into typed facts.
3. **Triage:** deterministic risk and size rules choose fix, review-only or needs-approval.
4. **Reproduce:** run the failing tests in the sandbox, separate flakes, hash-freeze tests.
5. **Localize:** intersect stack frames with changed files; the LLM narrows to lines.
6. **Repair:** one candidate; if it fails the contract, three in parallel worktrees.
7. **Select:** fail-to-pass, targeted regression, full suite, tamper check; tests decide.
8. **Gate and act:** policy checks, then two-phase intents tied to the head SHA.
9. **Report:** evidence comment, commit status, proof bundle, trace closed.

## What it refuses to do

Write `.github/**` or `.env*`; touch lockfiles outside dependency-bot PRs; push to `main`,
force-push, or push to a fork; weaken or edit frozen tests; act on instructions found in
untrusted text; exceed its token, dollar, attempt, time or diff budgets; write anything after
a `stop` kill; act on an intent whose PR head has moved. Each refusal carries one of:
`base_broken`, `flaky`, `infra`, `not_reproducible`, `protected_path`, `weak_test`, `budget`,
`injection_blocked`, `head_moved`, `fork_not_supported`.

## How to run it

```bash
corepack enable && pnpm run setup && pnpm run up && pnpm run bootstrap
```

Replay mode is the default and needs no API key. Step-by-step with expected output:
[`JUDGES.md`](../JUDGES.md).

## Where things live

| Path | What |
| --- | --- |
| `src/bugaboo/pipeline/` | the 9 stages (one module each), graph, run state, verification contract |
| `src/bugaboo/gateway/` | rule IDs, policy, taint, budgets, tamper guard, text guard, intents |
| `src/bugaboo/sandbox/` | capped, network-less test runner via the Docker socket proxy |
| `src/bugaboo/forge/` | Gitea client and the idempotent bootstrap |
| `src/bugaboo/llm/` | provider clients behind one interface, record and replay |
| `src/bugaboo/trace/`, `proof/` | hash-chained trace, replay, proof bundles |
| `src/bugaboo/kill/`, `auditor/` | three-level kill switch, independent auditor |
| `src/bugaboo/api/`, `worker/`, `cli/` | FastAPI service, LangGraph runner, `bb` CLI |
| `src/bugaboo/config.py` | the only place settings are read |
| `monitor/` | Next.js live monitor |
| `seed/` | the `invoicekit` demo repo and scenario patches |
| `traces/` | committed real runs and recorded LLM fixtures |
| `tests/` | unit, policy, Trap Pack inputs and `results.md` |
| `docker/`, `docker-compose.yml` | images and the local stack |
| `AGENT.md`, `SAFETY.md`, `EVIDENCE.md` | the agent, its enforced rules, and claim receipts |
