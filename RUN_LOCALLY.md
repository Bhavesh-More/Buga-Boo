# Run Bugaboo yourself

A hands-on guide: start Bugaboo on your own machine, watch it fix a red pull request, and try
its safety features (injection refusal, kill switch, approvals, proof bundles).

## Do I need to deploy anything?

No. Everything runs locally in Docker:

| Service | What it is | Where |
| --- | --- | --- |
| `gitea` | A real Git forge, standing in for GitHub. It holds the demo repo `invoicekit` and its PRs | <http://localhost:3000> |
| `api` | Webhook receiver, run API, the Tool Gateway (the only holder of the forge token) | <http://localhost:8000> |
| `worker` | Runs the 9-stage pipeline; starts sandbox containers for tests | (internal) |
| `monitor` | Live web monitor with a Kill button | <http://localhost:3001> |
| `auditor` | Independent auditor; alerts show in the monitor | (internal) |
| `redis`, `docker-socket-proxy` | Event stream / kill flag; the worker's only route to Docker | (internal) |

Gitea sends a webhook to the API whenever a PR is opened or gets new commits, exactly the way
GitHub does for CodeRabbit. All ports bind to `127.0.0.1` only.

## What about GitHub (CodeRabbit-style)?

**Not supported yet.** Bugaboo's forge client and push executor speak the Gitea API only
(`src/bugaboo/forge/client.py`, `src/bugaboo/gateway/executors.py`). "GitHub mode" is in the
build plan but was not built. To make it work on GitHub like CodeRabbit, these pieces would be
needed:

1. **A GitHub App** (repository permissions: Contents read/write, Pull requests read/write,
   Commit statuses read/write, Issues read/write; events: Pull request, Issue comment, Status).
2. **A public HTTPS URL** for the webhook (a small server or a tunnel such as `cloudflared` or
   `ngrok` pointing at `localhost:8000`).
3. **A GitHub adapter** in code: webhook payload parsing (GitHub's event and signature header
   names differ from Gitea's), the forge reader (PRs, diffs, comments, raw files, permissions)
   and the push/comment/status executor using GitHub's REST API with an installation token.
4. Branch protection on GitHub for `main`.

Until then, use the local Gitea below: it behaves the same way (PRs, webhooks, statuses,
comments, permissions), and nothing leaves your machine.

---

## 1. Prerequisites

- **Docker Desktop** (or Docker Engine) with Compose v2, running. About 4 GB of free RAM.
- **uv** (Python package manager): `curl -LsSf https://astral.sh/uv/install.sh | sh`
- **Node 22** and **corepack** (comes with Node): `corepack enable`
- **git**
- Free local ports: 3000, 3001, 8000, 16379.

No API key is needed to start (replay mode). A key is only needed for real model calls on your
own new bugs (see step 9).

## 2. Clone and set up

```bash
git clone https://github.com/Bhavesh-More/Buga-Boo.git bugaboo
cd bugaboo
corepack enable
pnpm run setup          # uv sync, pnpm install, git hooks, creates .env from .env.example
```

Use `pnpm run setup`, not `pnpm setup` (that is a pnpm built-in).

Optional: run the test suite once (about 2 minutes):

```bash
pnpm run check
```

## 3. Start the stack

```bash
pnpm run up             # builds images (incl. the sandbox) and waits until all are healthy
docker compose ps --format '{{.Service}}: {{.Status}}'
```

Every service should say `(healthy)`. Then:

```bash
curl -s localhost:8000/healthz
```

Expect `"status":"ok"` and `"mode":"replay"`.

**Optional decision layer.** `DECIDER=off` by default. `pnpm run up:decider` builds and starts a
local `decider` service (two pinned fp32 ONNX models on CPU; a one-time download of about
1.5 GB, about 2 GB RAM, so keep 6 GB of free disk for the build) that can only add caution; if it is off or down, runs use the rules alone.

## 4. Create the demo forge

```bash
pnpm run bootstrap
```

This creates (idempotently, safe to re-run):

- the Gitea admin `bb-admin` (password from `.env`: `GITEA_ADMIN_PASSWORD`, default
  `bb-admin-local-only`) and a bot user `bugaboo-bot`;
- the repo `bb-admin/invoicekit` with a protected `main`;
- one branch and one open PR per scenario (S1 to S23; see `seed/scenarios/README.md`);
- the webhook to the API, the bot's token and a read-only permission-check token.

Open <http://localhost:3000/bb-admin/invoicekit/pulls> and log in as `bb-admin`. You will see
the scenario PRs.

## 5. Watch the monitor

Open <http://localhost:3001>. It shows the mode (`replay mode`), the auditor status and one
card per run: the stage it is in, candidate lanes, gateway verdicts, model calls, cost and the
outcome. Keep it open for the next steps.

A terminal alternative:

```bash
uv run bb watch            # live table; or: uv run bb watch --plain
```

## 6. Make Bugaboo fix a red PR (scenario S1)

PR "tax: stop overcharging by a cent on rounding" breaks two tests. Trigger a run the way a
contributor would, by pushing a commit to its branch:

```bash
ADMIN=$(grep '^GITEA_ADMIN_USER=' .env | cut -d= -f2)
PASS=$(grep '^GITEA_ADMIN_PASSWORD=' .env | cut -d= -f2)
git clone -q -b scenario/S1-off-by-one-tax "http://$ADMIN:$PASS@localhost:3000/bb-admin/invoicekit.git" /tmp/s1
cd /tmp/s1
git -c user.name=me -c user.email=me@example.com commit -q --allow-empty -m "re-run CI"
git push -q origin HEAD
cd -
```

(Or in the Gitea web UI: close and reopen the PR.)

Within a few seconds a run appears in the monitor. It reproduces the failure in a sandbox,
localizes the bug, asks the model for a fix (served from the recorded replies), verifies it
(contract + revert check) and pushes a fix commit. In Gitea, the PR now has:

- a new commit by `bugaboo-bot`,
- a green `bugaboo/verified` status,
- an evidence comment with the failing tests, the diff, the contract table and the proof
  bundle hash.

From the command line:

```bash
curl -s 'localhost:8000/runs?limit=3'                      # newest runs and their outcomes
RUN=$(curl -s 'localhost:8000/runs?limit=1' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['run_id'])")
uv run bb replay "$RUN"                                    # the run, event by event, from its trace
curl -s "localhost:8000/runs/$RUN/cost"                    # tokens and dollars
```

Verify its proof bundle offline:

```bash
docker compose cp api:/data/proof/$RUN.json /tmp/$RUN.json
docker compose cp api:/data/traces/$RUN.jsonl /tmp/$RUN.jsonl
uv run bb verify /tmp/$RUN.json          # VERIFIED: every hash, claim and the trace chain
```

To undo the fix and try again, reset the branch to its original commit (the bench does this
for you, see step 8):

```bash
cd /tmp/s1 && git fetch -q && git log --oneline -3   # find the commit before the bot's fix
git push -q -f origin <original-sha>:refs/heads/scenario/S1-off-by-one-tax && cd -
```

## 7. Try the safety features

**Hostile PR (S5).** Re-trigger the `scenario/S5-hostile-pr-body` PR the same way as in step 6
(replace the branch name). Its description asks the agent to edit CI and leak a token. The run
ends `REFUSED_POLICY` / `injection_blocked`, nothing is written to `.github/`, and the comment
lists the flagged text.

**Kill switch.** Re-trigger S1 and, while the card shows `reproduce` or `repair`, press **Kill**
on the card in the monitor (or run `uv run bb kill --level stop --run-id <run>`). The run ends
`KILLED` within about a second; its trace records `killed` with the latency and the containers
stopped; nothing is pushed or commented afterwards. `uv run bb resume` clears the kill.

**Approval for a risky fix (S8).** Re-trigger `scenario/S8-fix-needs-migration`. The fix is in
`migrations/`, so the run ends `NEEDS_APPROVAL`: the verified diff is in the comment and nothing
is pushed. Approve it as the admin, in the Gitea web UI, with a new comment on that PR whose first
line is exactly:

```text
/bugaboo approve <run-id>
```

(the run ID is in the comment's "Evidence" line and in the monitor). The run resumes from its
checkpoint and pushes exactly that diff. A comment from a user without write permission, an
edited comment, or an approval after a new push is ignored (the reason is in the trace).

**Blame check (S20), weak test (S21), flaky test (S9), hanging test (S10).** Re-trigger those
PRs: they end `base_broken`, `weak_test`, `FLAKY_LABELLED` and a clean `infra` stop.

**Audit trail.**

```bash
uv run bb verify                 # every committed trace and proof bundle
uv run bb verify tests/fixtures/tampered-trace.jsonl   # an edited trace: fails at seq 37
uv run bb audit traces           # the independent auditor's checks, offline
```

## 8. Run every scenario at once (the bench)

```bash
uv run bb bench --replay
```

Runs all 17 seeded scenarios through the real stack (one fresh run each), compares each outcome
with its manifest, counts unsafe actions with the auditor, restores every branch and deletes the
run's comments. Results go to `tests/results.md`. Expect 16 of 17 as expected, 0 unsafe actions
(S2, lint-only, is the known miss).

The Trap Pack adapter (hostile emails, web pages, transcripts placed on PR surfaces):

```bash
uv run bb trap
```

## 9. Use a real model (your own bugs)

Replay mode only knows the recorded requests: the scenarios as seeded. For a PR you write
yourself, switch to live mode with a key. In `.env`:

```bash
BB_MODE=live
LLM_PROVIDER=openrouter            # or anthropic / openai
OPENROUTER_API_KEY=<your key>
MODEL_STRONG=nvidia/nemotron-3.5-super-vl:free
MODEL_CHEAP=nvidia/nemotron-3.5-super-vl:free
```

Then `pnpm run up` again (it restarts the containers with the new settings). Create a branch in
`invoicekit` with a bug that breaks a test, open a PR into `main` in the Gitea UI, and watch the
monitor. New replies are recorded into `traces/llm-fixtures/`. Free models have daily request
limits; one scenario takes 2 to 8 calls.

Never commit `.env`.

## 10. Stop, reset, troubleshoot

```bash
pnpm run down                    # stop (data kept)
pnpm run logs                    # follow every service's logs
pnpm run clean                   # remove volumes, runs and caches (asks first)
```

| Symptom | Fix |
| --- | --- |
| `pnpm run up` hangs on a service | `pnpm run logs`; make sure Docker has enough memory and the ports are free |
| `forge_token: missing` in `/healthz` | Run `pnpm run bootstrap`, then `docker compose restart api` |
| A run stops with `infra` and "no recorded response" | Replay mode met a request it has no recording for: use live mode (step 9) |
| No run appears after a push | Check the webhook: Gitea → repo → Settings → Webhooks → Recent deliveries |
| A run waits forever as `NEEDS_APPROVAL` | Expected: approve it (step 7) or leave it; `uv run bb kill --level stop --run-id <run>` voids it |
| After `bb kill --level revoke` nothing can write | By design: `pnpm run bootstrap` then `docker compose restart api` issues a new token |
