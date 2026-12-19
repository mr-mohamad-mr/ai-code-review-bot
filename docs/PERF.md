# Performance ledger

Measure → change one thing → re-measure the same way → keep only what beats the noise.
Harness: in-process `TestClient`, SQLite in memory, 500 reviews × 8 findings, 30 requests per
endpoint, median and p95, two runs each. Machine: the CI-like Linux sandbox used for development.

| Change | Baseline → Result | Verdict | Why |
|---|---|---|---|
| `GET /reviews?limit=500`: return `JSONResponse` instead of a dict | median 167–234 ms → 57–68 ms (p95 305–323 → 83–87 ms) | kept | rows are already JSON-native; FastAPI's `jsonable_encoder` walked ~4,000 finding dicts per call |
| `/dashboard` (72 ms), `/api/stats` (53 ms), `/dashboard/findings` (39 ms), `/metrics` (11 ms) | measured only | no change | well under a 200 ms p95 budget for an operator page |
| diff parse + render of a 20,000-line patch | 132 ms median | no change | GitHub stops sending patches long before this size |
