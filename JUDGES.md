# JUDGES.md: fresh clone to demo to verified proof

Exact steps for a human or a coding agent. Every command is non-interactive. Expected output
is shown under each step. If a step's output differs, that is a bug in this repo.

> **Status (C00 scaffold):** steps 1 to 5 work today. Steps 6 to 8 are placeholders that print
> "not implemented yet" and exit 3, until the commits named next to them.

## 0. Prerequisites

Docker with Compose v2 running, `uv`, Node 22 and `corepack`. Free local ports 3000, 3001,
8000 and 16379. No API key.

## 1. Clone and set up

```bash
git clone <this repo> bugaboo && cd bugaboo
corepack enable
pnpm run setup
```

Expect the last line: `setup done. Next: pnpm run up && pnpm run bootstrap`.
(`pnpm run setup`, not `pnpm setup`: the latter is a pnpm built-in.)

## 2. Checks

```bash
pnpm run check
```

Expect ruff, mypy, pytest, ESLint, Prettier, tsc and vitest all to pass, exit code 0.
After step 5, `pnpm run test:live` also runs the forge client against the real local Gitea.

## 3. Start the stack

```bash
pnpm run up
docker compose ps --format '{{.Service}} {{.Status}}'
```

Expect `pnpm run up` to return only after every service is healthy, then six lines ending in
`(healthy)`: `gitea`, `redis`, `docker-socket-proxy`, `api`, `worker`, `monitor`.

## 4. Health and monitor

```bash
curl -s localhost:8000/healthz
curl -s localhost:3001 | grep -o 'replay mode'
```

Expect `{"status":"ok","mode":"replay","version":"0.1.0","redis":"ok","forge_token":"missing"}`
before bootstrap (`"present"` after), then `replay mode`.

## 5. Bootstrap the forge (twice, to show idempotency)

```bash
pnpm run bootstrap && pnpm run bootstrap
```

Expect both runs to end with `bootstrap.done repo=bb-admin/invoicekit`. The first run reports
`created=['main', 'scenario/S1-off-by-one-tax']` and `opened=[1]`; the second reports
`already seeded`, `already open` and `token_valid` instead. Open
<http://localhost:3000/bb-admin/invoicekit/pulls/1>: PR #1, "tax: stop overcharging by a cent
on rounding", changes only `invoicekit/tax.py` and breaks 2 of the repo's 30 tests.

### 5b. A webhook opens a run

```bash
G=localhost:3000/api/v1/repos/bb-admin/invoicekit
AUTH="$(grep '^GITEA_ADMIN_USER=' .env | cut -d= -f2):$(grep '^GITEA_ADMIN_PASSWORD=' .env | cut -d= -f2)"
for st in closed open; do
  curl -s -o /dev/null -u "$AUTH" -X PATCH \
    -H 'content-type: application/json' -d "{\"state\":\"$st\"}" $G/pulls/1
done
sleep 3; curl -s localhost:8000/runs
```

Expect one run for PR 1 with `"action":"reopened"` and `"status":"QUEUED"` (the `closed`
event is ignored). Repeating the two commands adds no run: same head SHA, same run.

### 5c. Tests run in the locked sandbox

```bash
pnpm run sandbox:smoke
```

Expect JSON with `"mount": "volume-subpath"`, `"passed": 28` and exactly two `"failed"` tests:
`tests/test_invoice.py::test_total_with_half_cent_tax` and
`tests/test_tax.py::test_tax_rounds_half_up`. `pnpm run sandbox:smoke main` gives 30 passed.

## 6. A full run, unattended

```bash
uv run bb run --pr 1
```

Expect a trace table with `chain=OK`: `run_opened`, `run_queued` (API), then `run_started`, a
`stage_start` / `stage_end` pair for each of the 9 stages (`trigger` … `report`), an `outcome`
row and `run_finished` (worker), and a final line `outcome REVIEW_ONLY: …`, exit code 0.
Stage 4 shows three `sandbox_run` rows, `tests_at_head`, `reproduced` with the two S1 tests
and `tests_frozen`; stage 5 shows `localized` (top: `invoicekit/tax.py`, `round_half_up`).
In replay mode with no recorded model replies yet, stage 6 (repair) ends with a `stage_error`
`LLMReplayMissError` naming the missing recording and the outcome is `REFUSED_POLICY`
(refusal `infra`); nothing is pushed, and the bot posts a refusal comment and a `failure`
status on PR 1. `pnpm run test:live` includes the full S1 loop (red PR → verified fix commit
→ green status → evidence comment) with a scripted model, restoring the forge afterwards. `pnpm run demo` runs the same thing for scenario S1.

## 7. Verify the proof bundle and trace

```bash
uv run bb verify proof/run-20261129T044550-b7bb6ad0.json   # S1 fix: 11 offline checks
uv run bb verify traces                                    # every committed trace's hash chain
uv run bb verify tests/fixtures/tampered-trace.jsonl       # an edited trace: exit 1 at seq 37
uv run bb audit traces                                     # the independent auditor's checks
uv run bb replay run-20261129T044550-b7bb6ad0              # the run, event by event
```

With the stack up, `docker compose exec worker bb verify --rerun /data/proof/<run>.json` also
re-runs the failing tests at the head commit (they must fail) and with the diff (they must pass).

## 8. Kill switch

```bash
pnpm run kill --level stop                 # all runs; or --run-id <id>
curl -s localhost:8000/kill                # what is engaged
uv run bb resume                           # clear pause/stop (signed)
```

Press it while a run's tests are in the sandbox: the run ends `KILLED`, the container is gone,
nothing is pushed or commented, and the run's trace holds `killed` with `latency_ms`.

## Clean up

```bash
pnpm run down            # keep data
pnpm run clean --yes  # remove volumes, runs and caches
```
