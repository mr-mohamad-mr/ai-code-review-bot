"""Demo data for the dashboard.

Everything here is **synthetic and labelled as such**: repositories live under the
``demo/`` owner, SHAs are made up, and no GitHub or LLM call is made. Findings come
from a fixed table so the numbers are reproducible. Use it to look at the dashboard
without installing the App:

    python -m reviewbot seed-demo --db demo.db
    REVIEWBOT_DB=demo.db python -m reviewbot serve
"""
from __future__ import annotations

import hashlib

from .models import Finding, PullRequestRef, ReviewResult, ReviewStatus
from .store import Store

DEMO_OWNER = "demo"
_DAY = 86400.0
_BASE = 1_700_000_000.0  # fixed epoch so seeded data is deterministic

# (repo, pr, provider, seconds, status, findings[(severity, category, path, line, message)], publish)
_SPEC = [
    ("demo/storefront", 12, "heuristic", 1.2, "done",
     [("critical", "security", "app/db.py", 25, "Hard-coded secret in source"),
      ("major", "security", "app/db.py", 5, "SQL built with an f-string; use parameters"),
      ("minor", "style", "src/ui.js", 4, "console.log left in code")],
     {"posted": 3, "duplicates": 0, "resolved": 0}),
    ("demo/storefront", 12, "heuristic", 1.1, "done",
     [("major", "security", "app/db.py", 5, "SQL built with an f-string; use parameters")],
     {"posted": 0, "duplicates": 1, "resolved": 2}),
    ("demo/storefront", 15, "openai", 6.4, "done",
     [("major", "bug", "app/cart.py", 41, "Possible None dereference when the cart is empty"),
      ("minor", "performance", "app/cart.py", 77, "Query inside a loop")],
     {"posted": 2, "duplicates": 0, "resolved": 0}),
    ("demo/api-gateway", 3, "heuristic", 0.9, "done",
     [("major", "security", "gw/tls.py", 18, "TLS verification disabled (verify=False)"),
      ("minor", "bug", "gw/retry.py", 9, "Bare except swallows errors")],
     {"posted": 2, "duplicates": 0, "resolved": 0}),
    ("demo/api-gateway", 4, "openai", 7.9, "failed", [], {}),
    ("demo/api-gateway", 5, "openai", 5.1, "done",
     [("info", "style", "gw/routes.py", 3, "Unused import"),
      ("minor", "maintainability", "gw/routes.py", 52, "Function exceeds 80 lines")],
     {"posted": 2, "duplicates": 0, "resolved": 0, "errors": ["HTTP 502 from GitHub (demo)"]}),
    ("demo/docs-site", 8, "heuristic", 0.4, "done", [], {"posted": 0, "duplicates": 0, "resolved": 0}),
    ("demo/docs-site", 9, "heuristic", 0.6, "skipped", [], {}),
]


def seed_demo(store: Store) -> int:
    """Insert the demo reviews; returns how many were created. Idempotent per database
    (a second call creates nothing)."""
    created = 0
    saved_clock = store.clock
    try:
        for i, (repo, number, provider, secs, status, finds, publish) in enumerate(_SPEC):
            sha = hashlib.sha1(f"demo-{repo}-{number}-{i}".encode(), usedforsecurity=False).hexdigest()
            t = _BASE + (i // 2) * _DAY + i * 3600
            store.clock = lambda t=t: t
            rid = store.claim_review(repo, number, sha, f"demo-delivery-{i}", retry_failed=False)
            if rid is None:
                continue
            store.clock = lambda t=t + secs: t  # finished `secs` after it was claimed
            owner, name = repo.split("/")
            pr = PullRequestRef(owner=owner, repo=name, number=number, head_sha=sha)
            findings = [Finding(severity=s, category=c, path=p, line=ln, message=m, source=provider)
                        for s, c, p, ln, m in finds]
            st = ReviewStatus(status)
            res = ReviewResult(pr=pr, status=st, provider=provider, findings=findings,
                               summary=f"[demo data] {len(findings)} finding(s)" if st is ReviewStatus.DONE else "",
                               reason="demo failure" if st is ReviewStatus.FAILED else
                               ("demo: draft PR" if st is ReviewStatus.SKIPPED else ""))
            store.save_result(rid, res)
            if publish:
                store.save_publish(rid, publish)
            created += 1
    finally:
        store.clock = saved_clock
    return created
