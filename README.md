# AI Code Review Bot

[![CI](https://github.com/mr-mohamad-mr/ai-code-review-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/mr-mohamad-mr/ai-code-review-bot/actions/workflows/ci.yml)

A GitHub App that reviews pull requests. It receives PR webhooks, reads the diff, runs a **pluggable review core** (an offline rule engine, or any OpenAI-compatible LLM, including a free local model via Ollama), and keeps only findings that sit on lines the PR actually added. Results are posted as inline comments, a summary and a check run, and tracked in a built-in dashboard.

Built by Mamad Mirza (full-stack developer, London, UK) — [GitHub](https://github.com/mr-mohamad-mr) · [LaborX](https://laborx.com/freelancers/users/id476418).

![Architecture: GitHub pull request events go to /webhook, the review engine, providers and the SQLite store; the publisher posts back to the GitHub API; the dashboard and /metrics read the results](docs/architecture.svg)

## Features
- Secure webhook receiver: HMAC-SHA256 signature check, delivery dedupe, one review per commit
- GitHub App auth: RS256 app JWT, cached installation tokens
- Exact unified-diff parser (renames, deletions, binaries, multi-hunk line numbers)
- Per-repo `.ai-review.yml`: provider, model, severity floor, include/exclude globs, size limits, custom instructions, disabled rules
- Providers: `heuristic` (no API key, deterministic, offline) and `openai` (OpenAI / OpenRouter / Ollama / vLLM)
- Validation layer against hallucinated line numbers, duplicates and noise
- Posts to the PR: inline comments on the exact added line, one-click ```` ```suggestion ```` fixes, a sticky summary comment, and an `AI Code Review` check run with annotations
- No repeat comments on new pushes (content fingerprints survive line shifts); fixed issues are marked "no longer flagged"
- An invalid `.ai-review.yml` is explained on the PR instead of failing silently
- Dashboard: reviews, findings by severity / repository / category, provider stats, publish stats
- Prometheus `/metrics`: webhook outcomes, reviews by status and provider, review duration histogram, findings by severity, publish outcomes (no extra dependency, bounded labels)
- `python -m reviewbot review-diff my.diff` — review a local diff, non-zero exit on major issues (CI gate)

## Quick start
```bash
pip install -e ".[dev]"
python -m pytest -q                       # all tests run offline
git diff main | python -m reviewbot review-diff -

# look at the dashboard with synthetic, clearly labelled demo data (no GitHub, no LLM)
python -m reviewbot seed-demo --db demo.db
REVIEWBOT_DB=demo.db python -m reviewbot serve     # http://localhost:8000/dashboard
```

## Run as a GitHub App
1. Create a GitHub App with webhook URL `https://<host>/webhook`, a webhook secret, permissions: Pull requests (read & write), Contents (read), Checks (read & write), Issues (write); subscribe to **Pull request** events.
2. Configure the environment (see table), then run it with Docker:
```bash
cp .env.example .env     # fill in; never commit it
docker compose up --build
```
Compose starts in **dry-run** mode (reviews are stored, nothing is posted); set `REVIEWBOT_DRY_RUN=0` to post. Data lives in the `reviewbot-data` volume; the container runs as a non-root user with a `/healthz` healthcheck.

## Environment
| Variable | Meaning | Default |
|---|---|---|
| `GITHUB_WEBHOOK_SECRET` | secret used to verify webhook signatures | — |
| `GITHUB_APP_ID` | GitHub App id | — |
| `GITHUB_PRIVATE_KEY` / `GITHUB_PRIVATE_KEY_PATH` | App private key (PEM text or file path) | — |
| `GITHUB_TOKEN` | personal token instead of an App (testing) | — |
| `GITHUB_BOT_LOGIN` | bot account login, e.g. `my-bot[bot]`, tightens comment ownership | — |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | for `provider: openai` (Ollama: `http://localhost:11434/v1`) | `gpt-4o-mini` |
| `ALLOWED_REPOS` | comma-separated `owner/repo` allow-list; empty = all | all |
| `REVIEWBOT_DB` | SQLite path | `reviewbot.db` |
| `REVIEWBOT_DRY_RUN` | `1` = review and store, post nothing | off |
| `DASHBOARD_TOKEN` | require `?token=` or `Authorization: Bearer` for dashboard, `/api/*` and `/metrics` | open |

## `.ai-review.yml` (all keys optional)
```yaml
provider: heuristic        # or openai (any OpenAI-compatible endpoint)
min_severity: minor        # info | minor | major | critical
fail_on: critical          # check run fails at/above this; "none" never fails
suggestions: true          # attach suggestion blocks when a fix is known
max_comments: 30
exclude: ["docs/**"]
```

## Dashboard
`/dashboard` (reviews, findings by severity/repo/category, provider failure rate and average duration, publish stats), `/dashboard/reviews/{id}`, `/dashboard/findings?severity=&repo=`; JSON at `/api/stats` and `/api/findings`. `/healthz` and `/webhook` never require the token.

## Metrics
`GET /metrics` serves the Prometheus text format. Labels come only from small fixed sets (outcome, status, provider, severity); repo names, PR numbers and error text stay in logs and the store, and every metric is capped at 50 series.

| Metric | Type | Labels |
|---|---|---|
| `reviewbot_webhook_deliveries_total` | counter | `outcome`: queued, duplicate, ignored, unauthorized, bad_request, too_large |
| `reviewbot_reviews_total` | counter | `status`, `provider` |
| `reviewbot_review_duration_seconds` | histogram | `provider` |
| `reviewbot_findings_total` | counter | `severity` |
| `reviewbot_findings_dropped_total` | counter | — |
| `reviewbot_publish_total` | counter | `outcome`: ok, error, skipped (dry run) |

```yaml
# prometheus.yml
scrape_configs:
  - job_name: reviewbot
    authorization: { credentials: <DASHBOARD_TOKEN> }   # only when the token is set
    static_configs: [{ targets: ["reviewbot:8000"] }]
```
Example alert: `sum(rate(reviewbot_reviews_total{status="failed"}[15m])) / sum(rate(reviewbot_reviews_total[15m])) > 0.2`.

## Tests
`python -m pytest -q` — fully offline: GitHub is a stateful fake on `httpx.MockTransport` (`tests/fake_github.py`), including an end-to-end test webhook → engine → publisher → dashboard. The diff parser also has property-based tests (Hypothesis, `tests/test_diff_properties.py`) that generate thousands of hunks and check roundtrip, line numbering and rejection of malformed hunks; they found that form feeds inside a source line broke parsing (fixed). See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Built with skills
Patterns taken from agent skills in [Mamad's skills library](https://github.com/mr-mohamad-mr/agent-skills-index). Each skill was read in full and applied to the code below; none of their text ships in this repo.

| Skill | Source | What it changed here |
|---|---|---|
| security-and-hardening | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | `/reviews` API now needs the dashboard token; security headers (CSP `default-src 'none'`, nosniff, `X-Frame-Options: DENY`, no-referrer, COOP); webhook body size capped while streaming, before HMAC |
| agent-security-hardening | [affaan-m/ECC](https://github.com/affaan-m/ECC) | PR title/body sent to the model inside a per-request nonce `<untrusted-…>` block, diffs in a fence the content cannot close, model output markers defanged before posting ([ADR-0004](docs/adr/0004-untrusted-pr-content-in-prompts.md)) |
| sharp-edges | [trailofbits/skills](https://github.com/trailofbits/skills) | `.ai-review.yml` read from the base commit so a PR cannot switch its own review off ([ADR-0003](docs/adr/0003-repo-config-from-base-branch.md)); `serve` binds 127.0.0.1 by default (Docker opts into 0.0.0.0) |
| property-based-testing | [trailofbits/skills](https://github.com/trailofbits/skills) | Hypothesis properties for the diff parser, and one proving untrusted text can never close the prompt block or fence |
| tdd | [mattpocock/skills](https://github.com/mattpocock/skills) | each fix landed red-to-green in `tests/test_hardening.py` |
| verification-before-completion | [obra/superpowers](https://github.com/obra/superpowers) | every fix checked by reverting it and watching its test fail; full suite run before each commit |
| observability-and-instrumentation | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | Prometheus `/metrics` (RED, bounded labels); `LOG_FORMAT=json` structured logs carrying `delivery_id`, with a test that no secret reaches the log |
| performance-optimization | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | measured before changing; `/reviews?limit=500` 167–234 ms → 57–68 ms ([docs/PERF.md](docs/PERF.md)) |
| ci-cd-and-automation | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | CI split into lint (ruff), test matrix 3.11/3.12 and dependency audit, with concurrency and timeouts |
| gha-security-review | [getsentry/skills](https://github.com/getsentry/skills) | workflow review: read-only `permissions`, `persist-credentials: false`, no untrusted input in `run:` |
| supply-chain-risk-auditor | [trailofbits/skills](https://github.com/trailofbits/skills) | audit of 9 direct and 22 locked transitive deps (no known advisories); `pip-audit` gate in CI; `uv.lock` committed |
| modern-python | [trailofbits/skills](https://github.com/trailofbits/skills) | ruff config (E,F,W,B,UP,I,S,SIM,RUF) with every finding fixed, `StrEnum`, `collections.abc`, `datetime.UTC` |
| documentation-and-adrs | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | [ADRs 0001–0005](docs/adr/README.md): providers, SQLite idempotency, base-branch config, untrusted prompt content, STRIDE threat model |
| design-doc-mermaid | [spillwavesolutions/design-doc-mermaid](https://github.com/spillwavesolutions/design-doc-mermaid) | webhook-to-review sequence diagram in [ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| fireworks-tech-graph | [yizhiyanhua-ai/fireworks-tech-graph](https://github.com/yizhiyanhua-ai/fireworks-tech-graph) | architecture diagram (`docs/architecture.svg`, source `docs/diagram/architecture.json`, validated with its `check` command) |
| git-workflow-and-versioning | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | one atomic Conventional Commit per change, `CHANGELOG.md`, SemVer release v1.1.0 |

## License
MIT — Mamad Mirza
