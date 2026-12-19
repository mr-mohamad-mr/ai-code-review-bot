# Architecture

![Architecture diagram](architecture.svg)

The diagram source is `docs/diagram/architecture.json` (fireworks-tech-graph, Style 1). Re-render with `fireworks.py render architecture docs/diagram/architecture.json docs/architecture.svg` and check it with `fireworks.py check docs/architecture.svg`.

```
GitHub ──webhook──▶ /webhook (FastAPI)
                     │ verify X-Hub-Signature-256 (HMAC, constant time)
                     │ dedupe X-GitHub-Delivery (SQLite)
                     │ decide(): pull_request opened/synchronize/reopened/ready_for_review
                     │ claim_review(repo, PR, head SHA)  — one review per commit
                     ▼
               background task ──▶ ReviewEngine
                                    1. .ai-review.yml at head SHA → RepoConfig
                                    2. PR files (paginated) → FileDiff (unified diff parser)
                                    3. select: removed / binary / include+exclude globs / size / max_files
                                    4. batch by changed-line budget
                                    5. provider.review(batch)  ← pluggable (heuristic | openai-compatible | yours)
                                    6. validate: only added lines, severity floor, dedupe, cap
                                    ▼
                               ReviewResult → Store (reviews table) → GET /reviews
                                    ▼
                               ReviewPublisher (skipped when REVIEWBOT_DRY_RUN=1)
                                    1. check run "AI Code Review" → in_progress (before the review starts)
                                    2. config invalid? → sticky config-error comment + failing check, stop
                                    3. read our existing inline comments → fingerprints already on the PR
                                    4. post only new findings: PR review(s) of ≤50 inline comments, ```suggestion blocks
                                       422 "line could not be resolved" → bisect, list the bad one in the summary
                                    5. edit earlier comments whose finding is gone → "✅ No longer flagged"
                                    6. sticky summary issue comment (edited in place every push)
                                    7. complete check run: conclusion from fail_on, annotations in batches of 50
```

## Webhook to review, in order

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub
    participant W as POST /webhook
    participant S as Store (SQLite)
    participant E as ReviewEngine
    participant P as Provider (heuristic / LLM)
    participant Pub as ReviewPublisher

    GH->>W: pull_request event + X-Hub-Signature-256
    W->>W: size cap while streaming, then HMAC check
    alt bad signature or over 25 MB
        W-->>GH: 401 / 413
    end
    W->>S: record_delivery(X-GitHub-Delivery)
    alt delivery seen before
        W-->>GH: 202 duplicate
    end
    W->>S: claim_review(repo, PR, head SHA)
    W-->>GH: 202 queued
    Note over W,Pub: background task, logs carry delivery_id
    E->>GH: .ai-review.yml at the BASE commit (ADR-0003)
    E->>GH: PR files and patches
    E->>P: batches, PR text inside an untrusted block (ADR-0004)
    P-->>E: findings JSON
    E->>E: keep findings on added lines only, dedupe, cap
    E->>S: save_result
    Pub->>GH: check run, inline review comments, summary
    Pub->>S: save_publish
```

Decisions behind this flow are recorded in [`docs/adr/`](adr/README.md).

## Publishing rules
* **Fingerprints, not line numbers.** Each finding gets a 16-hex id from file + category + message (line references stripped) + the *content* of the flagged line, with an occurrence index for identical lines. It is hidden in the comment (`<!-- reviewbot:fp=… -->`), so a rebase or an edit above the line does not re-post the comment.
* **Ownership.** Only comments by a Bot account (or exactly `GITHUB_BOT_LOGIN`) count as ours; a human pasting a marker cannot suppress or get edited. Replies in a thread are ignored.
* **Resolution is conservative.** An earlier comment is marked resolved only when its file was reviewed again (or left the PR / was deleted) and the finding list was not capped by `max_comments`. A resolved issue that comes back is posted again.
* **Check run conclusion.** `failure` at/above `fail_on` (default `critical`; `none` never fails), `success` otherwise, `skipped` for disabled/draft/no files, `neutral` when the provider or GitHub failed (a bot outage never blocks merges), `failure` for an invalid config.
* **Never noisy.** Reviews are posted with event `COMMENT` (blocking is the check run's job); no review is posted when nothing is new; the summary is edited, not re-posted, and not touched when unchanged.
* **Stale results.** When a newer commit of the same PR has already been claimed, an older review only completes its own commit's check run, so the conversation never goes backwards.
* **Permissions.** Needs `pull_requests: write`, `checks: write`, `contents: read`, `metadata: read`. Missing `checks: write` is logged and the review is still posted.

## Components
| Module | Role |
|---|---|
| `webhook.py` | HMAC verification, event → `PullRequestRef` decision |
| `github.py` | GitHub App auth (RS256 JWT, cached installation tokens), PR files, contents, raw diff; reviews, review/issue comments, check runs |
| `diff.py` | Unified diff parser with exact old/new line numbers; renames, binaries, deletions, "\ No newline" |
| `config.py` | `.ai-review.yml` schema (strict), gitignore-style globs, default excludes (lockfiles, builds, images) |
| `llm/` | `ReviewProvider` protocol, prompt builder (numbered diff lines), tolerant JSON parser, registry |
| `llm/heuristic.py` | Offline rules: secrets, injection (SQL/shell/eval), unsafe YAML/pickle, TLS off, bare except, mutable defaults, debug leftovers |
| `llm/openai_compat.py` | Any OpenAI-compatible endpoint (OpenAI, OpenRouter, local Ollama/vLLM) |
| `engine.py` | Orchestration and validation; partial provider failures don't lose the review |
| `store.py` | SQLite: delivery idempotency, review records, per-commit claim (BEGIN IMMEDIATE) |
| `publisher.py` | Inline review comments, suggestion blocks, sticky summary, check run + annotations, dedupe/resolution, config errors |
| `app.py` | Webhook + review API; background task: check start → review → store → publish |
| `metrics.py` | Dependency-free Prometheus counters and histogram (RED), bounded labels, 50-series cap per metric; served at `/metrics` |

## Guarantees
* Unsigned or wrongly signed requests are rejected before parsing.
* A redelivered webhook and a second event for an already reviewed commit do not trigger a second review; a FAILED review can be retried.
* Model output can never place a comment on a line that isn't an added line of a reviewed file (hallucinated lines are dropped and counted).
* A provider error in one batch keeps findings from the others; only a total failure marks the review FAILED.
* Diff lines are split on `\n` only, so form feeds or U+2028 inside source lines cannot shift line numbers (checked by property-based tests).

## Roadmap
* Structured JSON logs with the delivery id as correlation id.
* OpenTelemetry traces around provider calls.

## Dashboard (stage 3)
`dashboard.py` is pure: `compute_stats(store.list())` aggregates review records; renderers return escaped HTML strings. `app.py` wires routes behind an optional `DASHBOARD_TOKEN`.
