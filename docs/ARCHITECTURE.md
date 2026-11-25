# Architecture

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
```

## Components
| Module | Role |
|---|---|
| `webhook.py` | HMAC verification, event → `PullRequestRef` decision |
| `github.py` | GitHub App auth (RS256 JWT, cached installation tokens), PR files, contents, raw diff |
| `diff.py` | Unified diff parser with exact old/new line numbers; renames, binaries, deletions, "\ No newline" |
| `config.py` | `.ai-review.yml` schema (strict), gitignore-style globs, default excludes (lockfiles, builds, images) |
| `llm/` | `ReviewProvider` protocol, prompt builder (numbered diff lines), tolerant JSON parser, registry |
| `llm/heuristic.py` | Offline rules: secrets, injection (SQL/shell/eval), unsafe YAML/pickle, TLS off, bare except, mutable defaults, debug leftovers |
| `llm/openai_compat.py` | Any OpenAI-compatible endpoint (OpenAI, OpenRouter, local Ollama/vLLM) |
| `engine.py` | Orchestration and validation; partial provider failures don't lose the review |
| `store.py` | SQLite: delivery idempotency, review records, per-commit claim (BEGIN IMMEDIATE) |
| `app.py` | Webhook + review API |

## Guarantees
* Unsigned or wrongly signed requests are rejected before parsing.
* A redelivered webhook and a second event for an already reviewed commit do not trigger a second review; a FAILED review can be retried.
* Model output can never place a comment on a line that isn't an added line of a reviewed file (hallucinated lines are dropped and counted).
* A provider error in one batch keeps findings from the others; only a total failure marks the review FAILED.

## Roadmap
* Stage 2: post the review back to GitHub — one PR review with inline comments (+ suggestion blocks), summary comment, check run, stale-comment handling on new pushes, config error surfaced on the PR.
* Stage 3: dashboard (reviews, findings by severity/repo, provider stats).
* Stage 4: full test pass, demo data, Docker, final README.
