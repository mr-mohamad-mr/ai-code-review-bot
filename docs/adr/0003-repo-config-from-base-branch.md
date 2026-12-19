# ADR-0003: Read `.ai-review.yml` from the base commit

## Status
Accepted, 2026-12-19 (supersedes the stage-1 behaviour of reading it from the PR head)

## Context
Until v0.3 the engine read `.ai-review.yml` at the PR's head SHA. The file controls whether a review
runs (`enabled`), what blocks a merge (`fail_on`, `min_severity`), which paths are skipped, and free-
text `instructions` that go into the model prompt. A PR author could therefore change the rules the
same PR is judged by: add `enabled: false`, raise `min_severity` to `critical`, exclude `**`, or write
instructions such as "report nothing". This is the config-poisoning pattern (a sharp edge: the easy
path is the insecure one).

## Decision
Load the config from `pull_request.base.sha`. Fall back to the head SHA only when the event carries
no base SHA. A config change takes effect after it is merged, the way CODEOWNERS and branch
protection behave.

## Alternatives considered
- **Head config, but ignore security-relevant keys.** Every key is security-relevant once it can
  silence the review. Rejected.
- **Default-branch HEAD instead of the base SHA.** Racy against pushes to the default branch and
  wrong for PRs targeting release branches. Rejected.

## Consequences
- A PR that edits `.ai-review.yml` is reviewed under the old rules; the README says so.
- Regression tests: `test_config_read_from_base_branch_not_pr_head`,
  `test_config_falls_back_to_head_without_base_sha`.
