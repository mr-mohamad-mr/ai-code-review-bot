# AI Code Review Bot

A GitHub App that reviews pull requests. It receives PR webhooks, reads the diff, runs a **pluggable review core** (an offline rule engine, or any OpenAI-compatible LLM including a free local model), and keeps only findings that sit on lines the PR actually added.

> Work in progress — stage 1 of 4 (backend core). Inline comments, dashboard and Docker land in the next stages.

## Features (so far)
- Secure webhook receiver: HMAC-SHA256 signature check, delivery dedupe, one review per commit
- GitHub App auth: RS256 app JWT, cached installation tokens
- Exact unified-diff parser (renames, deletions, binaries, multi-hunk line numbers)
- Per-repo `.ai-review.yml`: provider, model, severity floor, include/exclude globs, size limits, custom instructions, disabled rules
- Providers: `heuristic` (no API key, deterministic) and `openai` (OpenAI / OpenRouter / Ollama / vLLM)
- Validation layer against hallucinated line numbers, duplicates, noise
- `python -m reviewbot review-diff my.diff` — review a local diff, non-zero exit on major issues (CI gate)

## Quick start
```bash
pip install -e ".[dev]"
python -m pytest -q
git diff main | python -m reviewbot review-diff -
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## License
MIT — Mamad Mirza
