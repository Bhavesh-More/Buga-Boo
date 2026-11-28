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

S2 to S23 land in C31.
