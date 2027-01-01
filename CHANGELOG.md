# Changelog

All notable changes to this project. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [SemVer](https://semver.org/).

## [Unreleased]
### Fixed
- Diff parser: paths that git quotes (non-ASCII such as `caf\303\251.py`, tabs, quotes) are decoded instead of kept as escaped literals, so review comments anchor to the real file.
- Diff parser: pure renames with quoted paths, and mode-only changes on paths containing spaces or ` b/`, resolve to the right path instead of an empty or truncated one.

## [1.1.0] - 2026-12-19
### Security
- `/reviews` and `/reviews/{id}` require the dashboard token when one is set.
- Security headers on every response (CSP `default-src 'none'`, nosniff, frame deny, no-referrer, COOP).
- Webhook body size is capped while streaming, before the HMAC check.
- `.ai-review.yml` is read from the PR's base commit, so a PR cannot disable or weaken its own review.
- PR text goes to the model inside a nonce-tagged untrusted block; model text is defanged before posting.
- `serve` binds 127.0.0.1 by default.

### Added
- Structured JSON logs (`LOG_FORMAT=json`) with the GitHub delivery id on every line.
- ADRs 0001–0005 and `docs/PERF.md`; sequence diagram in `docs/ARCHITECTURE.md`.
- CI lint (ruff) and dependency audit (pip-audit) jobs; `uv.lock`.

### Fixed
- Demo data no longer double-counts review duration.
- `/reviews?limit=500` about 3x faster.

## [1.0.0] - 2026-11-28
- First public release: webhook receiver, diff analysis, heuristic and OpenAI-compatible providers, inline comments, dashboard, Docker.

[1.1.0]: https://github.com/mr-mohamad-mr/ai-code-review-bot/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/mr-mohamad-mr/ai-code-review-bot/releases/tag/v1.0.0
