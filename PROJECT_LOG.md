# PROJECT_LOG — ai-code-review-bot (flagship 5)

Stages: (1) architecture + backend core · (2) inline comments (posting reviews to GitHub) · (3) dashboard · (4) final pass: full tests, demo data, Docker, final README, publication.
Up to 2 stages a day (09:00 / 17:00 Tehran), skipped when usage is high. Each stage ends with tests actually run and green.

## Status
- [x] Stage 1 — architecture + backend core (2026-11-25) — 128 tests passed
- [ ] Stage 2 — inline comments  ← NEXT
- [ ] Stage 3 — dashboard
- [ ] Stage 4 — final pass + publication (public repo mr-mohamad-mr/ai-code-review-bot, CV entry, profile README featured), then assign headless-commerce (b3be1177-ac05-46e8-a0f2-f4fe762b5b56)

## Stage 1 — 2026-11-25
Built (Python 3.12, FastAPI, pydantic v2, httpx, PyYAML, PyJWT[crypto], SQLite):
- `webhook.py` HMAC verify + event decision; `github.py` App JWT, cached installation tokens, paginated PR files, contents, raw diff.
- `diff.py` unified diff parser (per-file patches and full git diffs; renames, deletions, binaries, strict hunk length checks).
- `config.py` strict `.ai-review.yml` schema + gitignore-style globs + default excludes.
- `llm/` provider protocol, registry, prompt with numbered new-file lines, tolerant JSON parsing; `heuristic` (16 offline rules) and `openai` (OpenAI-compatible, works with local Ollama).
- `engine.py` select → batch → review → validate (added lines only, severity floor, dedupe, cap); partial-failure tolerant.
- `store.py` delivery idempotency, per-commit claim with retry of failed; `app.py` /webhook, /reviews, /reviews/{id}, /healthz; CLI `serve` and `review-diff`.
Tests: `python -m pytest -q` → **128 passed** (webhook 17, config 24, diff 15, github 7, providers 32, engine 14, store 6, app 11, cli 2). 6+3 consecutive green runs. All offline (httpx.MockTransport, fixtures). Bugs caught: JSON span picking `{` inside a `[...]` answer; over-long hunks silently accepted.

Notes for stage 2:
- `github.py`: create_review(event=COMMENT, comments=[{path, line, side=RIGHT, body}]), batch ≤ 50 comments per request; suggestion blocks (```suggestion) when Finding.suggestion set.
- Summary as review body; check run (`checks:write`) with conclusion by max severity.
- On synchronize: skip findings already posted (fingerprint hidden in comment body `<!-- reviewbot:fp -->`), mark outdated ones.
- Surface config errors as one PR comment. Handle 422 "line could not be resolved" by falling back to the summary.
