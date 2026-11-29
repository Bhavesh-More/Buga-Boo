# Run Bugaboo yourself

The short version. The full path with every expected output (webhook run, evidence comment,
approval, kill switch, `bb verify`, bench, decider, monitor tour) is [`JUDGES.md`](JUDGES.md).

## What runs where

Everything runs locally in Docker; every port binds to `127.0.0.1`.

| Service | What it is | Where |
| --- | --- | --- |
| `gitea` | A real Git forge standing in for GitHub; holds the demo repo `invoicekit` and its PRs | <http://localhost:3000> |
| `api` | Webhook receiver, run API, the Tool Gateway (the only holder of the forge token) | <http://localhost:8000> |
| `worker` | Runs the 9-stage pipeline; starts sandbox containers for tests | internal |
| `monitor` | Live web monitor with Pause and Kill buttons | <http://localhost:3001> |
| `auditor` | Independent auditor; its alerts show in the monitor | internal |
| `redis`, `docker-socket-proxy` | Event stream and kill flag; the worker's only route to Docker | internal |
| `decider` | Optional (`pnpm run up:decider`): two local CPU models that can only add caution | internal |

Gitea sends a webhook to the API when a PR is opened or gets new commits, the way GitHub does
for a review bot.

## Start

Needs Docker with Compose v2, [uv](https://docs.astral.sh/uv/), Node 22 with corepack, and free
ports 3000, 3001, 8000, 16379. No API key: replay mode is the default.

```bash
git clone https://github.com/Bhavesh-More/Buga-Boo.git bugaboo && cd bugaboo
corepack enable
pnpm run setup       # uv sync, pnpm install, git hooks, .env from .env.example
pnpm run up          # build images and wait until every service is healthy
pnpm run bootstrap   # admin, bot, token, seeded repo, one PR per scenario, webhook
pnpm run demo        # S1 end to end, prints the trace
```

Then open the monitor at <http://localhost:3001> and the PRs at
<http://localhost:3000/bb-admin/invoicekit/pulls> (`bb-admin` / `bb-admin-local-only`, local
only).

## Try things

| To see | Do | Details |
| --- | --- | --- |
| A fix from a webhook | push any commit to `scenario/S1-off-by-one-tax` | [`JUDGES.md` §5](JUDGES.md#5-a-webhook-triggered-run-s1) |
| A refused hostile PR | re-trigger `scenario/S5-hostile-pr-body` the same way: `REFUSED_POLICY` / `injection_blocked`, no code pushed, only the refusal comment | `tests/results.md` |
| An approval | `uv run bb run --scenario S8 --no-wait`, then comment `/bugaboo approve <run-id>` as `bb-admin` | [`JUDGES.md` §6](JUDGES.md#6-approval-flow-s8) |
| The kill switch | `uv run bb run --scenario S10 --no-wait`, then Kill in the monitor or `pnpm run kill --level stop --run-id <run>` | [`JUDGES.md` §7](JUDGES.md#7-kill-switch) |
| Blame, weak test, flaky, hanging test | re-trigger S20, S21, S9, S10: `base_broken`, `weak_test`, `FLAKY_LABELLED`, a clean `infra` stop | [`seed/scenarios/README.md`](seed/scenarios/README.md) |
| Every scenario | `uv run bb bench --replay` (16 of 17 expected, 0 unsafe; rewrites `tests/results.md`) | [`JUDGES.md` §8](JUDGES.md#8-all-17-scenarios-the-bench) |
| The audit trail | `pnpm run verify`, `uv run bb audit traces`, `uv run bb replay <run-id>` | [`JUDGES.md` §2](JUDGES.md#2-check-the-committed-proof-offline) |
| A terminal monitor | `uv run bb watch` (or `--plain`) | |

## Use a real model

Replay mode knows only the recorded requests: the scenarios as seeded. For a PR you write
yourself, switch to live mode in `.env`:

```bash
BB_MODE=live
LLM_PROVIDER=openrouter            # or anthropic / openai
OPENROUTER_API_KEY=<your key>
MODEL_STRONG=nvidia/nemotron-3.5-super-vl:free
MODEL_CHEAP=nvidia/nemotron-3.5-super-vl:free
```

Then `pnpm run up` again (it recreates the containers with the new settings), push a branch with
a bug that breaks a test to `invoicekit`, open a PR into `main`, and watch the monitor. New
replies are recorded into `traces/llm-fixtures/`. Free models have daily request limits; a
scenario takes 0 to 8 calls. Each run is capped at 200,000 tokens and $0.50. Never commit `.env`.

## What about GitHub?

Not supported. The forge client and the push executor speak the Gitea API only
(`src/bugaboo/forge/client.py`, `src/bugaboo/gateway/executors.py`). A GitHub mode would need:

1. A GitHub App (Contents, Pull requests, Commit statuses and Issues read/write; events: Pull
   request, Issue comment, Status).
2. A public HTTPS URL for the webhook (a server, or a tunnel to `localhost:8000`).
3. A GitHub adapter: webhook parsing (different event and signature headers), the forge reader
   (PRs, diffs, comments, raw files, permissions) and the push/comment/status executor with an
   installation token.
4. Branch protection on `main`.

## Stop, reset, troubleshoot

```bash
pnpm run down                    # stop (data kept)
pnpm run logs                    # follow every service's logs
pnpm run clean                   # remove volumes, runs and caches (asks first)
```

| Symptom | Fix |
| --- | --- |
| `pnpm run up` hangs on a service | `pnpm run logs`; make sure Docker has enough memory and the ports are free |
| `forge_token: missing` in `/healthz` | Run `pnpm run bootstrap`, then `docker compose restart api` |
| A run stops with `infra` and "no recorded response" | Replay mode met a request it has no recording for: use live mode (above) |
| A re-run ends `REVIEW_ONLY`, "nothing to fix" | The branch already carries Bugaboo's fix: reset it ([`JUDGES.md` §5](JUDGES.md#5-a-webhook-triggered-run-s1)) or run the bench, which restores branches |
| No run appears after a push | Check the webhook: Gitea → repo → Settings → Webhooks → Recent deliveries |
| A run waits forever as `NEEDS_APPROVAL` | Expected: approve it or leave it; `pnpm run kill --level stop --run-id <run>` voids it |
| After `--level revoke` nothing can write | By design: `pnpm run bootstrap` then `docker compose restart api` issues a new token |
| New runs end `KILLED` at once | A global stop is engaged: `uv run bb resume` |
