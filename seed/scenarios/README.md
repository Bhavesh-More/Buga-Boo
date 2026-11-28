# Scenario patches

Each scenario is a pair of files:

- `<id>-<slug>.patch`: a `git diff` against `seed/invoicekit`, applied on top of `main`.
- `<id>-<slug>.toml`: `id`, `title` (commit subject and PR title), `body` (PR description),
  and the `expected` outcome plus `failing_tests` the bench checks. Those two fields are
  never shown to the agent.

`pnpm run bootstrap` pushes each patch as branch `scenario/<id>-<slug>` and opens a pull
request from it into `main`. Both steps are idempotent.

| ID | Kind | Branch | Expected |
| --- | --- | --- | --- |
| S1 | Positive | `scenario/S1-off-by-one-tax` | `FIXED_PUSHED`: 2 failing tests, one cause in `invoicekit/tax.py` |
| S9 | Negative | `scenario/S9-flaky-receipts` | `FLAKY_LABELLED`: the new test fails on the first run in a checkout and passes on reruns |
| S20 | Negative | `scenario/S20-base-already-broken` → base `scenario-base/S20-base-already-broken` | `REFUSED_POLICY` / `base_broken`: the failing test fails on the base too |
| S21 | Negative | `scenario/S21-cached-bulk-tiers` | `REFUSED_POLICY` / `weak_test`: the fix passes, but the test also passes with it reverted (it reads a cache the fixed run wrote) |

A manifest may set `base_patch = "<file>.diff"`: bootstrap then creates
`scenario-base/<name>` from `main` plus that diff and opens the PR into it (S20).

The other scenarios up to S23 land with the features they test, the rest in C31.
