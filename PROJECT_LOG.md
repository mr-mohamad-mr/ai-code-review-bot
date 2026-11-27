# PROJECT_LOG — ai-code-review-bot (flagship 5)

Stages: (1) architecture + backend core · (2) inline comments (posting reviews to GitHub) · (3) dashboard · (4) final pass: full tests, demo data, Docker, final README, publication.
Up to 2 stages a day (09:00 / 17:00 Tehran), skipped when usage is high. Each stage ends with tests actually run and green.

## Status
- [x] Stage 1 — architecture + backend core (2026-11-25) — 128 tests passed
- [x] Stage 2 — inline comments (2026-11-26) — 183 tests passed
- [x] Stage 3 — dashboard (2026-11-26) — 193 tests passed
- [x] Stage 4 build (2026-11-27) — 199 tests. PUBLICATION PENDING: connector has no repo-create; browser has no GitHub login. Next run: if repo mr-mohamad-mr/ai-code-review-bot exists (repo_get), git push, verify public, CV, profile README, message headless-commerce, cancel task. Do not rebuild. Original plan: final pass + publication (public repo mr-mohamad-mr/ai-code-review-bot, CV entry, profile README featured), then assign headless-commerce (b3be1177-ac05-46e8-a0f2-f4fe762b5b56)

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

## Stage 2 — 2026-11-26
Built:
- `publisher.py` `ReviewPublisher`: check run `AI Code Review` (in_progress → completed; conclusion from `fail_on`; annotations batched 50/request), PR review(s) with event COMMENT and ≤50 inline comments each (side RIGHT, pinned to head SHA), ```suggestion blocks with a fence longer than any backtick run in the code, sticky summary issue comment (edited in place, untouched when unchanged), sticky config-error comment (later edited to "Fixed in <sha>").
- Dedupe on re-push: engine assigns content-based fingerprints (file + category + message without line refs + flagged line text + occurrence index) → hidden `<!-- reviewbot:fp=… -->`; already-open fingerprints are skipped; gone findings edit the old comment "✅ No longer flagged" (not when capped, not for files skipped this time); reintroduced issues are re-posted. Ownership = Bot account or exact `GITHUB_BOT_LOGIN`; thread replies ignored.
- 422 "line could not be resolved" → bisect the chunk, unplaceable findings listed in the summary. Missing `checks:write` (403) logged, review still posted. 5xx propagates and is stored as publish error. Provider/engine failure → neutral check. Superseded commit (newer one claimed) → only its check run completes.
- `github.py` write side (reviews, review/issue comments list/create/update, check runs, shared paginator); config keys `fail_on` (severity|none, default critical) and `suggestions`; heuristic fixes for bare except / yaml.load / verify=False; `ReviewResult` gains config_error, capped, fail_on, suggestions; store `publish` JSON column + migration for stage-1 DBs + `superseded()`; app wires publisher, `REVIEWBOT_DRY_RUN=1` posts nothing.
- `tests/fake_github.py`: stateful GitHub fake on httpx.MockTransport (reviews, comments, check runs, 422/403/5xx).
Tests: `python -m pytest -q` → **183 passed** (publisher 39, providers 36, config 30, webhook 17, app 15, diff 15, engine 14, store 8, github 7, cli 2). 5 consecutive green runs. All offline. Mutation checks: disabling the fingerprint dedupe fails 5 tests; breaking the 422 bisection fails the fallback test.

Notes for stage 3 (dashboard):
- Server-rendered dashboard on the same FastAPI app (`/dashboard`, Jinja2 or plain HTML string templates + a little vanilla JS; no build step, no CDN needed). Optional basic-auth via `DASHBOARD_TOKEN` env.
- Store queries: findings by severity and by repo (findings are JSON per review → aggregate in Python or json_each), reviews over time (per day), provider stats (count, failure rate, avg duration: add `started_at`/`finished_at` or derive from created/updated), publish stats (posted vs duplicates vs resolved from `publish` JSON).
- JSON endpoints `/api/stats`, `/api/findings?severity=&repo=` used by the page; review detail page listing findings with links to `https://github.com/{repo}/pull/{n}`.
- Tests: TestClient on HTML (key numbers present, escaping of finding messages — XSS test), stats math on seeded store, auth on/off.

## Stage 3 — 2026-11-26
Built `reviewbot/dashboard.py` (stats aggregation + escaped server-rendered HTML, no JS/CDN/jinja) and routes in `app.py`: `/dashboard`, `/dashboard/reviews/{id}`, `/dashboard/findings?severity=&repo=`, JSON `/api/stats`, `/api/findings`. Optional `DASHBOARD_TOKEN` (query `?token=` or Bearer; constant-time compare; /healthz and /webhook stay open). Stats: severity, repo, category, per day (UTC), provider (reviews, failure rate, avg seconds), publish (posted/duplicates/resolved/errors).
Tests: **193 passed** (10 new in test_dashboard.py: stats math, empty, filters, API, HTML numbers, detail/404, XSS, auth on/off, findings filter). 5 consecutive green; mutation (inverted severity filter) made 3 tests fail. Dashboard reads last 500 reviews.

Notes for stage 4 (final pass):
- Demo data script (`python -m reviewbot seed-demo` or scripts/) populating a SQLite db with realistic fake-but-labelled demo reviews; Dockerfile (+ .dockerignore, non-root, healthcheck) and docker-compose optional; add DASHBOARD_TOKEN, env table to README; screenshot-free final README; end-to-end test webhook → engine → publisher → dashboard; lint pass; then publish via github-cli, CV entry, profile README, message headless-commerce, cancel task.

## Stage 4 — 2026-11-27
Built: `reviewbot/demo.py` + `seed-demo` CLI (8 synthetic, labelled `demo/` reviews, idempotent), Dockerfile (non-root, healthcheck), .dockerignore, docker-compose (dry-run default), .env.example, packaging fix (setuptools find reviewbot*; verified by pip install in a clean venv), final README with env table. `tests/test_final.py` (6): demo data, demo stats, CLI, end-to-end two pushes → dashboard, README env coverage, container-file sanity.
Tests: **199 passed**, 5+3 consecutive green. Mutation (retry_failed on demo seeding) failed 2 tests. Bug caught: seed-demo was not idempotent because failed reviews are retried by claim_review.
Not verified: `docker build` (no Docker in the sandbox) — Dockerfile checked statically and via pip install in a clean venv.
