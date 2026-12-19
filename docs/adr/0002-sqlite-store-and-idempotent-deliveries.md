# ADR-0002: SQLite store and idempotent deliveries

## Status
Accepted (recorded 2026-12-19; the design dates from stage 1)

## Context
GitHub redelivers webhooks on timeouts and on manual "Redeliver". `opened` and `synchronize` can
both arrive for one commit. Reviews must not be posted twice, and the service should run as one
small container.

## Decision
SQLite (WAL mode) behind `Store`, with two idempotency keys: the `X-GitHub-Delivery` id (insert-or-
ignore into `deliveries`) and a `UNIQUE (repo, number, head_sha)` row claimed inside
`BEGIN IMMEDIATE`. A failed review of the same SHA may be claimed again.

## Alternatives considered
- **PostgreSQL.** Better for many writers and replicas; adds a second service for a single-process
  bot. Rejected until the bot runs as more than one instance.
- **In-memory dedupe.** Lost on restart, so a redelivery after a deploy would post twice. Rejected.

## Consequences
- One process, one file to back up. Horizontal scaling needs a shared database first.
- The `deliveries` table grows by one row per webhook; pruning is a known follow-up.
