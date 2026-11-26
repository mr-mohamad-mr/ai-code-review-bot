# AI Code Review Bot

A GitHub App that reviews pull requests. It receives PR webhooks, reads the diff, runs a **pluggable review core** (an offline rule engine, or any OpenAI-compatible LLM including a free local model), and keeps only findings that sit on lines the PR actually added.

> Work in progress — stages 1–2 of 4 done (backend core, posting reviews). Dashboard and Docker land next.

## Features (so far)
- Secure webhook receiver: HMAC-SHA256 signature check, delivery dedupe, one review per commit
- GitHub App auth: RS256 app JWT, cached installation tokens
- Exact unified-diff parser (renames, deletions, binaries, multi-hunk line numbers)
- Per-repo `.ai-review.yml`: provider, model, severity floor, include/exclude globs, size limits, custom instructions, disabled rules
- Providers: `heuristic` (no API key, deterministic) and `openai` (OpenAI / OpenRouter / Ollama / vLLM)
- Validation layer against hallucinated line numbers, duplicates, noise
- Posts back to the PR: inline comments on the exact added line, one-click ```` ```suggestion ```` fixes, a sticky summary comment, and an `AI Code Review` check run with annotations
- No repeat comments on new pushes (content fingerprints survive line shifts); fixed issues are marked "no longer flagged"
- An invalid `.ai-review.yml` is explained on the PR instead of failing silently
- `python -m reviewbot review-diff my.diff` — review a local diff, non-zero exit on major issues (CI gate)

## `.ai-review.yml` (all keys optional)
```yaml
provider: heuristic        # or openai (any OpenAI-compatible endpoint)
min_severity: minor        # info | minor | major | critical
fail_on: critical          # check run fails at/above this; "none" never fails
suggestions: true          # attach suggestion blocks when a fix is known
max_comments: 30
exclude: ["docs/**"]
```

## Quick start
```bash
pip install -e ".[dev]"
python -m pytest -q
git diff main | python -m reviewbot review-diff -
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## License
MIT — Mamad Mirza

## Dashboard
`/dashboard` shows reviews, findings by severity/repository/category, provider stats (failure rate, average duration) and publish stats. JSON: `/api/stats`, `/api/findings?severity=&repo=`. Set `DASHBOARD_TOKEN` to require `?token=` or `Authorization: Bearer`.
