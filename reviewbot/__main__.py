"""CLI.

    python -m reviewbot serve [--host 0.0.0.0 --port 8000]
    python -m reviewbot seed-demo [--db demo.db]
    python -m reviewbot review-diff changes.diff [--config .ai-review.yml] [--json]

``review-diff`` runs the configured provider on a local ``git diff`` with no
GitHub involved, handy for trying rules or a local model before installing the App.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .config import load_config
from .diff import parse_unified_diff
from .engine import ReviewEngine
from .llm import default_registry
from .models import PullRequestRef


class LocalDiffSource:
    def __init__(self, diff_text: str, config_text: str | None):
        self.files = parse_unified_diff(diff_text)
        self.config_text = config_text

    async def get_file(self, owner, repo, path, ref, installation_id=None):
        return self.config_text if path == ".ai-review.yml" else None

    async def pr_file_diffs(self, owner, repo, number, installation_id=None):
        return self.files


async def review_diff(diff_text: str, config_text: str | None = None):
    load_config(config_text)  # fail fast on bad config
    engine = ReviewEngine(LocalDiffSource(diff_text, config_text), default_registry())
    pr = PullRequestRef(owner="local", repo="diff", number=0, head_sha="WORKTREE")
    return await engine.review(pr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reviewbot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1",
                   help="bind address; the Docker image passes 0.0.0.0 explicitly")
    s.add_argument("--port", type=int, default=8000)
    d = sub.add_parser("seed-demo", help="fill a SQLite db with labelled, synthetic demo reviews")
    d.add_argument("--db", default="demo.db")
    r = sub.add_parser("review-diff")
    r.add_argument("diff", help="path to a unified diff, or - for stdin")
    r.add_argument("--config")
    r.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "serve":  # pragma: no cover
        import uvicorn

        from .app import build_default_app
        uvicorn.run(build_default_app(), host=a.host, port=a.port)
        return 0

    if a.cmd == "seed-demo":
        from .demo import seed_demo
        from .store import Store
        store = Store(a.db)
        n = seed_demo(store)
        store.close()
        print(f"seeded {n} demo review(s) into {a.db}")
        return 0

    text = sys.stdin.read() if a.diff == "-" else Path(a.diff).read_text()
    cfg = Path(a.config).read_text() if a.config else None
    res = asyncio.run(review_diff(text, cfg))
    if a.json:
        print(json.dumps(res.model_dump(mode="json"), indent=2))
    else:
        print(res.summary or res.reason)
        for f in res.findings:
            print(f"{f.path}:{f.line}: [{f.severity.value}] {f.message}")
    return 1 if any(f.severity.rank >= 2 for f in res.findings) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
