# Holdout tests

Hidden tests for the seeded repo. Bootstrap never pushes them, so the agent never sees them.
After a fix is pushed, the bench (C33) runs them against the fixed code to catch fixes that
are overfitted to the visible failing tests (for example special-casing one amount).
They must pass on `main`.
