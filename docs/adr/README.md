# Architecture Decision Records

Decisions that would be expensive to reverse, with the context and the options rejected.
Format: `NNNN-title.md`, sections Status / Date / Context / Decision / Alternatives / Consequences.
Superseded records stay; a new record points back to the one it replaces.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-pluggable-review-providers.md) | Review providers behind one small protocol, offline heuristic by default | Accepted |
| [0002](0002-sqlite-store-and-idempotent-deliveries.md) | SQLite store; idempotency on delivery id and on (repo, PR, head SHA) | Accepted |
| [0003](0003-repo-config-from-base-branch.md) | Read `.ai-review.yml` from the PR's base commit, not its head | Accepted |
| [0004](0004-untrusted-pr-content-in-prompts.md) | PR-author text goes to the model inside a nonce-tagged untrusted block | Accepted |
| [0005](0005-threat-model-and-hardening.md) | Threat model (STRIDE per trust boundary) and the controls that answer it | Accepted |
