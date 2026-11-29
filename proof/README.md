# proof/

Proof bundles of verified fixes: one self-hashed JSON per run (`src/bugaboo/proof/bundle.py`),
written by the report stage and tied to the run's trace in `traces/` by the hash of its
`outcome` event.

```bash
uv run bb verify proof/<run>.json           # offline: hashes, claims, trace chain, cross-checks
uv run bb verify --rerun proof/<run>.json   # also: failing tests fail at head, pass with the diff
```

Exit code 0 means verified. Committed: `run-20261129T044550-b7bb6ad0.json`, S1 fixed and pushed
on the local stack (scripted model; real Gitea, Docker sandbox, gateway and trace).
