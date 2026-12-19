# ADR-0005: Threat model and hardening (v0.4)

## Status
Accepted, 2026-12-19

## Trust boundaries (source → validator → side effect)

| Boundary | Source | Validator | Side effect |
|---|---|---|---|
| Webhook | anyone on the internet | size cap while streaming, HMAC-SHA256 (`compare_digest`), delivery dedupe | review queued |
| Repo config | base branch of the repo | YAML schema (`config.py`) | review settings |
| PR content | PR author | nonce-tagged untrusted block | model prompt |
| Model output | LLM | JSON schema, line/path check against the diff, marker defang | PR comments, check run |
| Read APIs | operator / anyone who can reach the port | `DASHBOARD_TOKEN` (constant-time) | review data disclosed |

## STRIDE findings fixed in v0.4

| Threat | Finding | Fix | Test |
|---|---|---|---|
| Information disclosure | `/reviews` and `/reviews/{id}` returned findings (code excerpts of private repos) without `DASHBOARD_TOKEN`, while `/dashboard` and `/api/*` required it | same token guard | `test_reviews_api_requires_dashboard_token_when_set` |
| Tampering / elevation | PR could rewrite `.ai-review.yml` it is reviewed under | ADR-0003 | `test_config_read_from_base_branch_not_pr_head` |
| Tampering | prompt injection from PR text | ADR-0004 | property test |
| Tampering | model text could forge `fp=` markers | defang before publishing | `test_model_message_cannot_forge_fingerprint_marker` |
| Denial of service | whole body buffered before the 25 MB check | reject on `Content-Length`, count bytes while streaming | `test_declared_content_length_over_cap_rejected` |
| Information disclosure | dashboard links carry `?token=`; no Referrer-Policy | `Referrer-Policy: no-referrer`, CSP `default-src 'none'`, `nosniff`, `DENY` | `test_security_headers_on_every_response` |
| Sharp edge | `serve` bound `0.0.0.0` by default | default `127.0.0.1`; Docker passes `0.0.0.0` explicitly | — |
| Repudiation | no per-delivery audit trail | JSON logs with `delivery_id`; secret never logged | `test_webhook_logs_never_contain_secret` |

## Reviewed and cleared
- `.github/workflows/ci.yml`: `pull_request` (not `_target`), `contents: read`, no `${{ }}` in `run:`,
  first-party actions only, no secrets. No exploitable finding; `persist-credentials: false` added as
  defence in depth.
- Dependencies: no known advisory in the 9 direct or 22 locked transitive packages (supply-chain
  audit and `pip-audit`, 2026-12-19). Transitive coverage needed the new `uv.lock`.

## Open (not fixed, recorded)
- Rate limiting on `/webhook` and the read APIs (in-memory limits would be wrong behind several
  replicas; belongs at the reverse proxy for now).
- Retention for the `deliveries` table (see ADR-0002).
