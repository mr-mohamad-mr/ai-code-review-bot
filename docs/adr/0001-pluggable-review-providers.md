# ADR-0001: Review providers behind one small protocol

## Status
Accepted (recorded 2026-12-19; the design dates from stage 1, 2026-11-25)

## Context
The bot must run with no paid API (portfolio, CI, demo), and also with real LLMs when a key or a
local model is available. Model output is unreliable: invalid JSON, invented line numbers, duplicates.

## Decision
`ReviewProvider` is a protocol with one async method, `review(ReviewRequest) -> list[Finding]`.
Built in: `heuristic` (offline regex rules, the default) and `openai` (any OpenAI-compatible Chat
Completions endpoint, including a local Ollama). The engine, not the provider, validates every
finding: it must sit on an added line of a reviewed file, clear the severity floor, and be unique.

## Alternatives considered
- **One hard-wired vendor SDK.** Simplest, but needs a paid key for every test and demo. Rejected.
- **A plugin framework (entry points).** More flexible than the project needs; a registry of
  factories covers custom providers in a few lines. Rejected for now.

## Consequences
- Tests and CI run fully offline. Swapping models is configuration (`provider`, `model`).
- Validation lives in one place, so a weak model cannot post comments on lines outside the diff.
