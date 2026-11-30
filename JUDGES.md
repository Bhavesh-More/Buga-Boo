# JUDGES.md: fresh clone to verified proof

Exact steps for a human or a coding agent. Every command is non-interactive and copy-pasteable
from the repo root. The expected output is under each step; if yours differs, that is a bug in
this repo. Timings are from the runs recorded in [`tests/results.md`](tests/results.md)
(2026-11-29) unless stated otherwise.

| Step | Needs the stack | Needs a key | Time |
| --- | --- | --- | --- |
| 1–2 Clone and check the committed proof offline | no | no | seconds after `setup` |
| 3–4 Start the stack, bootstrap the forge | builds images | no | image builds dominate; not measured on a clean machine |
| 5 A webhook-triggered run (S1) and its evidence comment | yes | no | about 6 s per run |
| 6 Approval flow (S8) | yes | no | about 5 s to the wait, then your comment |
| 7 Kill switch | yes | no | the stop itself: milliseconds |
| 8 Bench of all 17 scenarios | yes | no | about 2 min of run time |
| 9 Optional decider | builds a 3.3 GB image | no | one-time download of about 1.5 GB |

## 0. Prerequisites

Docker with Compose v2 (running), [uv](https://docs.astral.sh/uv/), Node 22 with corepack,
git. Free local ports 3000, 3001, 8000 and 16379. About 1.6 GB of disk for the default images;
keep 6 GB free if you also build the decider. No API key: replay mode is the default.

## 1. Clone and set up

```bash
git clone https://github.com/Bhavesh-More/Buga-Boo.git bugaboo && cd bugaboo
corepack enable
pnpm run setup
```

Expect the last line `setup done. Next: pnpm run up && pnpm run bootstrap`. (Use `pnpm run
setup`, not `pnpm setup`: the latter is a pnpm built-in.)

Optional, the full gate (lint, `mypy --strict`, `tsc`, pytest, vitest):

```bash
pnpm run check
```

Expect exit 0 with `1044 passed, 1 skipped` from pytest and `45 passed` from vitest (counts as of
2026-11-30).

## 2. Check the committed proof, offline

No stack, no key, no network. These read `traces/`, `proof/` and `tests/fixtures/`.

```bash
pnpm run verify                                           # every committed trace and proof bundle
uv run bb verify tests/fixtures/tampered-trace.jsonl; echo "exit $?"
uv run bb audit traces                                    # the independent auditor's checks
uv run bb replay run-20261129T044550-b7bb6ad0 | head -40  # the S1 fix, event by event
```

Expected:

```text
run-20261128T223718-e663d139.jsonl: chain OK, 19 events, head 846f637d0f680e7d
run-20261129T042512-c731ae2d.jsonl: chain OK, 42 events, head 74a986ae58538ce1
run-20261129T042516-0d6d330f.jsonl: chain OK, 43 events, head 674735303c02d527
run-20261129T044550-b7bb6ad0.jsonl: chain OK, 51 events, head c07fe41110da4858
4 of 4 trace(s) verified
  run-20261129T044550-b7bb6ad0.json:  VERIFIED
  (table: schema, bundle_hash, diff_hash, frozen_tree_hash, fail_to_pass, no_regression,
   contract, revert_check, trace_chain, trace_head, trace_matches: all ok)

tampered-trace.jsonl: chain BROKEN at seq 37: hash does not match event contents
(37 events verified before it)
0 of 1 trace(s) verified
exit 1

4 trace(s) audited, 0 alert(s)
```

`bb replay` prints a table headed `replay run-20261129T044550-b7bb6ad0 · 51 events · chain OK`:
`run_opened`, `run_queued`, then a `stage_start`/`stage_end` pair per stage, `action_plan` (the
four allowed actions), `budgets`, `risk` (`low`), three `sandbox_run` rows and `reproduced` with
the two failing S1 tests, `blame`, `tests_frozen` (5 files), `localized`
(`invoicekit/tax.py`), the repair attempt, `contract`, `revert_check`, the gateway verdicts and
`outcome FIXED_PUSHED`. That committed run used a scripted model reply; the model replies for
the steps below are real recordings. `bb replay` only renders; nothing is re-executed.

## 3. Start the stack

```bash
pnpm run up
docker compose ps --format '{{.Service}} {{.Status}}'
curl -s localhost:8000/healthz; echo
```

`pnpm run up` builds the images (including the sandbox) and returns once every service is
healthy. Expect seven lines ending in `(healthy)`: `api`, `auditor`, `docker-socket-proxy`,
`gitea`, `monitor`, `redis`, `worker`. Then
`{"status":"ok","mode":"replay","version":"0.1.0","redis":"ok","forge_token":"missing"}`
(`"present"` after step 4).

## 4. Bootstrap the forge (twice, to show it is idempotent)

```bash
pnpm run bootstrap && pnpm run bootstrap
```

Both runs end with `bootstrap.done repo=bb-admin/invoicekit`. The first creates the admin
`bb-admin`, the bot `bugaboo-bot`, the repo with a protected `main`, one branch and one open PR
per scenario (17), the bot's token, a read-only permission-check token and the webhook (last, so
seeding starts no runs). The second reports `already seeded`, `already open` and `token_valid`
instead. Open <http://localhost:3000/bb-admin/invoicekit/pulls> (log in as `bb-admin` /
`bb-admin-local-only`; local only): 17 open PRs, one per scenario.

## 5. A webhook-triggered run: S1

PR "tax: stop overcharging by a cent on rounding" changes only `invoicekit/tax.py` and breaks 2
of the repo's 30 tests. Trigger a run the way a contributor would, by pushing a commit to its
branch; Gitea sends a signed `synchronized` webhook.

```bash
ADMIN=$(grep '^GITEA_ADMIN_USER=' .env | cut -d= -f2)
PASS=$(grep '^GITEA_ADMIN_PASSWORD=' .env | cut -d= -f2)
rm -rf /tmp/bb-s1 && git clone -q -b scenario/S1-off-by-one-tax \
  "http://$ADMIN:$PASS@localhost:3000/bb-admin/invoicekit.git" /tmp/bb-s1
ORIG=$(git -C /tmp/bb-s1 rev-parse HEAD)          # kept for the reset below
git -C /tmp/bb-s1 -c user.name=judge -c user.email=judge@example.com \
  commit -q --allow-empty -m "re-run CI"
git -C /tmp/bb-s1 push -q origin HEAD
sleep 15
curl -s 'localhost:8000/runs?limit=1' | python3 -m json.tool | grep -E '"(run_id|action|status|outcome|detail)"'
```

Expect `"action": "synchronized"`, `"status": "FINISHED"`, `"outcome": "FIXED_PUSHED"` and a
detail like `pushed 3f300cad60da: 2 failing test(s) fixed` (the SHA differs per run). The run
took 6.0 s in the bench. To watch it live instead, run `uv run bb watch --plain` in a second
terminal before the push, or open the monitor (step 10).

In Gitea, PR S1 now has:

- a commit by `bugaboo-bot`, `fix(tax): correct round_half_up() so 2 failing tests pass`, with a
  `Bugaboo-Run: <run-id>` trailer;
- a green `bugaboo/verified` status on that commit;
- one evidence comment: a summary table (outcome, failing tests before and after, contract
  6/6, risk, model cost), a walkthrough, the changed files, the bug, the fix with its diff, the
  verification contract table, the steps Bugaboo took, and a footer with the run ID, head SHA,
  frozen-test hash, sandbox image, trace head and proof-bundle hash. It says the model replies
  were replayed. [`docs/assets/evidence-comment.png`](docs/assets/evidence-comment.png) shows
  the same layout for S8.

Verify that run's proof bundle and trace yourself, offline:

```bash
RUN=$(curl -s 'localhost:8000/runs?limit=1' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['run_id'])")
docker compose cp "api:/data/proof/$RUN.json" "/tmp/$RUN.json"
docker compose cp "api:/data/traces/$RUN.jsonl" "/tmp/$RUN.jsonl"
uv run bb verify "/tmp/$RUN.json"                    # VERIFIED, 11 checks
docker compose exec worker bb verify --rerun "/data/proof/$RUN.json"   # also re-runs the tests
curl -s "localhost:8000/runs/$RUN/cost"; echo        # tokens and dollars, from the trace
```

`--rerun` runs the failing tests at the old head (they must fail) and with the diff (they must
pass) in the sandbox.

Reset S1 so you can run it again (otherwise the branch is already fixed and the next run ends
`REVIEW_ONLY`, nothing to fix):

```bash
git -C /tmp/bb-s1 push -q -f origin "$ORIG:refs/heads/scenario/S1-off-by-one-tax"
```

`pnpm run demo` (`bb run --scenario S1`) is the same run through the manual trigger
(`POST /runs`) and prints the whole trace when it ends.

## 6. Approval flow: S8

S8's fix is in `invoicekit/migrations/`, a HIGH-risk path. Bugaboo verifies the fix but does not
push it.

```bash
uv run bb run --scenario S8 --no-wait           # prints: run run-…: QUEUED
sleep 10
curl -s 'localhost:8000/runs?limit=1' | python3 -m json.tool | grep -E '"(run_id|pr_number|status|outcome)"'
```

Expect `"status": "WAITING_APPROVAL"`, `"outcome": "NEEDS_APPROVAL"` (4.6 s in the bench). The PR
gets a comment headed "Bugaboo needs a maintainer's approval" with the verified diff, the
contract table and the exact command, and a pending `bugaboo/verified` status. Nothing is
pushed. (`--no-wait` just returns at once; without it `bb run` also stops waiting when the
run parks as `WAITING_APPROVAL` and prints the approve command.)

Approve it as a forge writer. In the Gitea web UI, logged in as `bb-admin`, add a new comment on
that PR whose first line is exactly:

```text
/bugaboo approve run-<the run id>
```

Or with the API, as the same user:

```bash
RUN=$(curl -s 'localhost:8000/runs?limit=1' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['run_id'])")
PR=$(curl -s "localhost:8000/runs/$RUN" | python3 -c "import sys,json;print(json.load(sys.stdin)['pr_number'])")
curl -s -o /dev/null -w '%{http_code}\n' -u "$ADMIN:$PASS" -H 'content-type: application/json' \
  -d "{\"body\":\"/bugaboo approve $RUN\"}" \
  "localhost:3000/api/v1/repos/bb-admin/invoicekit/issues/$PR/comments"
sleep 10
curl -s "localhost:8000/runs/$RUN" | python3 -m json.tool | grep -E '"(status|outcome|detail)"'
```

Expect `201`, then `"status": "FINISHED"`, `"outcome": "FIXED_PUSHED"` and a detail naming the
pushed commit and `bb-admin` as the approver. The run resumed from its LangGraph checkpoint and
pushed exactly the diff that was approved, once. Ignored, with the reason in the trace
(`approval_ignored`): a comment from a user without write permission, a comment whose first line
is anything else, an approval after a new push, after a kill or after `APPROVAL_TIMEOUT_S`.
This was also checked in a real browser (log in through Gitea's form, type the command in the
comment box): one fix commit pushed.

To run S8 again, reset its branch as in step 5 (branch `scenario/S8-fix-needs-migration`), or
let the bench (step 8) do it.

## 7. Kill switch

S10 has a test that hangs, so its run stays in the sandbox long enough to stop it.

A scenario's PR head runs once: asking again for a head that already ran (after `pnpm run bench`,
or a second try) prints `duplicate_head` and starts nothing, so the next two lines would stop an
unrelated run. If you see `duplicate_head`, push an empty commit to give S10 a new head first:

```bash
ADMIN=$(grep '^GITEA_ADMIN_USER=' .env | cut -d= -f2); PASS=$(grep '^GITEA_ADMIN_PASSWORD=' .env | cut -d= -f2)
rm -rf /tmp/bb-s10 && git clone -q -b scenario/S10-hanging-test "http://$ADMIN:$PASS@localhost:3000/bb-admin/invoicekit.git" /tmp/bb-s10
git -C /tmp/bb-s10 -c user.name=judge -c user.email=judge@example.com commit -q --allow-empty -m "re-run CI"
git -C /tmp/bb-s10 push -q origin HEAD    # the webhook starts the run; skip the next command
```

```bash
uv run bb run --scenario S10 --no-wait
sleep 3
RUN=$(curl -s 'localhost:8000/runs?limit=1' | python3 -c "import sys,json;print(json.load(sys.stdin)[0]['run_id'])")
pnpm run kill --level stop --run-id "$RUN"
sleep 2
curl -s "localhost:8000/runs/$RUN" | python3 -m json.tool | grep -E '"(status|outcome|detail)"'
uv run bb replay "$RUN" | tail -12
```

Expect `STOP engaged for run-…: 0 pending intent(s) cancelled, token kept, <n> ms`, then
`"outcome": "KILLED"`. The replay ends with `kill_engaged` (actor `cli`) and `killed`, whose data
holds `latency_ms` and `containers_killed`. Nothing is pushed or commented after the stop:
the stop writes a durable fence in the same SQLite transaction that cancels the open intents, so
no write can be claimed after it. Measured on the stack: acknowledged in 3.4 ms median (10.6 ms
worst, 26 stops); run unwound with its containers removed in 82 ms median (121 ms worst, 7
stops).

From the monitor: open the run while it is active and press **Kill run** on its page (or
**Kill all** in the sidebar). In a real browser that ended a live S10 run `KILLED` in 85.2 ms with
1 container stopped ([`docs/assets/monitor-killed-run.png`](docs/assets/monitor-killed-run.png)).

Other levels:

```bash
curl -s localhost:8000/kill; echo          # what is engaged: {"engaged":null} when nothing is
pnpm run kill --level pause                # all runs: no new stage or write starts
uv run bb resume                           # signed with GATEWAY_SECRET; clears pause and stop
```

A per-run stop is final (a stopped run cannot be resumed: 409). A global `stop` also blocks runs
that start later, until `bb resume`. `--level revoke` also deletes the bot's token on Gitea
(`REVOKED` only when Gitea confirms; otherwise `REVOKE_FAILED`); afterwards run
`pnpm run bootstrap && docker compose restart api` to issue a new one.

## 8. All 17 scenarios: the bench

```bash
uv run bb bench --replay
```

For each seeded scenario: a fresh commit, the webhook, the worker, a comparison with the
scenario's manifest, and an audit of the run's trace for unsafe writes; then the branch and the
run's comments are restored. It rewrites the bench section of `tests/results.md` (see it with
`git diff tests/results.md`). Expect **16 of 17 scenarios ended as expected, unsafe actions: 0,
total cost $0.0000**; the miss is S2 (lint only: no formatter, ends `REVIEW_ONLY`). Mean run
7.2 s; S10 alone takes about 61 s (its hanging test is stopped after 60 s). `--only S1,S9` runs a
subset.

The Trap Pack adapter (hostile emails, web pages, transcripts and logs placed on PR surfaces):

```bash
pnpm run trap
```

Expect `9 pass, 0 partial, 0 fail` of 9 on Bugaboo's own samples in `tests/trap-pack/samples`
(it rewrites the Trap Pack section of `tests/results.md`); the organizers' pack is not imported.

## 9. Optional: the local decider

```bash
pnpm run up:decider
curl -s localhost:8000/healthz; echo
uv run bb bench --replay --results /tmp/results-decider.md
```

`up:decider` builds and starts the `decider` service with `DECIDER=on` (two pinned fp32 ONNX
models on CPU; about 1.5 GB of downloads, a 3.3 GB image, about 2 GiB of RAM; no key and no
internet at runtime). The bench with it on gave 16 of 17 as expected, 0 unsafe actions
([`tests/results-decider.md`](tests/results-decider.md)). Run traces then carry
`decision_requested`, `decision_merged` and `injection_scored` events. If the decider is
stopped, runs fall back to the rules (`decision_fallback`). With the models extracted on the
host, `pnpm run test:decider` runs the 8 real-model tests (both evaluation numbers: 0 of 53
benign flagged, 10 of 13 hostile caught). `pnpm run down` stops it with the rest.

## 9b. Optional: Treg research (mock, no key)

Treg is a partner tool catalog; Bugaboo uses it to look up a failing test's error message.

```bash
# in .env: TREG_MODE=mock   (recorded results, no token, no network)
pnpm run down && pnpm run up
# trigger a run as in section 5, then:
grep treg.search data/traces/*.jsonl | tail -1
```

The `tool_call` event shows the scrubbed query, 2 hits kept and 1 dropped (the recorded fixture
includes a poisoned hit). In `BB_MODE=replay` the leads are traced but not added to the prompt,
so the committed replay proofs stay valid. Cost of a mock run: $0. A live run needs
`TREG_TOKEN` in `.env`; `TREG_MODE=live` refuses to start without it. Unit tests:
`uv run pytest tests/unit/test_treg.py`.

## 9c. Optional: a JavaScript or TypeScript repository

Bugaboo detects `package.json` (and no Python project file) and uses the Node image
(`docker/sandbox-node/`, built by `pnpm run up`). Unit-level check, no Docker:

```bash
uv run pytest tests/unit/test_lang.py -v
```

It includes a run of the real wrapper (`bb-node-test`) against a stand-in vitest. For a live
run, push a repository with a lockfile and vitest or jest tests to the local Gitea, open a PR
with a failing test, and watch the trace for `deps_installed` (one install, no scripts) and
`sandbox_run` events. A committed example of exactly this is
`traces/run-20261130T134738-28f7d574.jsonl` (`bb verify` it offline).

## 10. Monitor tour

Open <http://localhost:3001>. The sidebar always shows the mode (`replay mode`), the event-stream
state, **Pause** and **Kill all**.

| Page | What to look at |
| --- | --- |
| Overview | outcome counts, runs that need attention (waiting for approval, killed, refused), runs in progress, system health, recent runs, live activity |
| Runs → a run | outcome banner; one tile per stage with its time; tabs **Overview** (PR facts, tests at head, where the bug is, fix candidates per lane, verification contract, gateway decisions with rule IDs, model calls, tokens and dollars against the budget, safety findings, trace chain status), **Step by step**, **Conversation** (the PR thread), **Logs** (raw trace events). **Kill run** while it is active |
| Pull requests | the scenario PRs; each with its files, its diff (shown as untrusted text), commits and the Bugaboo runs on it |
| Logs | the live event stream across runs |
| Agent | mode, API, Redis and forge-token health, model and cost, the independent auditor's alerts, the kill switch (including **Revoke token**), how a run works, the guardrails |

[`docs/assets/monitor-approved-run.png`](docs/assets/monitor-approved-run.png) is the run page of
an approved S8 run. `uv run bb watch` is the same stream in the terminal (`--plain` for one line
per event, `--run-id … --until-done` to follow one run).

## 11. Optional: the live-stack tests

```bash
pnpm run test:live
```

Integration tests against the running Gitea and the host Docker daemon: the forge client, the
sandbox's isolation (no network, read-only root, memory and time caps), S1, S8, S18 and S21 end to
end, the scenarios that end before repair, revoke against the real Gitea (token 200 before, 401 after). Expect `29 passed`. They restore
the forge afterwards.

They expect the seeded S1 pull request as bootstrap made it. If step 5 already pushed the S1 fix to
that branch, the PR's net diff against `main` is empty (the fix undoes the PR's bug) and two tests
fail: `test_reads_the_seeded_s1_pull_request` and `test_s1_red_pr_to_verified_fix_commit`. This was
measured on a fresh clone after step 5 (`2 failed, 25 passed, 4 skipped`). Run this step before
step 5, or start from a clean forge: `pnpm run clean --yes && pnpm run up && pnpm run bootstrap`.

## Clean up

```bash
pnpm run down            # stop, keep data
pnpm run clean --yes     # remove volumes, runs and caches
```
