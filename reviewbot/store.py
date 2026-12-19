"""SQLite persistence: webhook delivery idempotency + review records."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

from .models import ReviewResult, ReviewStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY,
    event TEXT NOT NULL,
    received_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    delivery_id TEXT,
    status TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    findings TEXT NOT NULL DEFAULT '[]',
    files_reviewed TEXT NOT NULL DEFAULT '[]',
    files_skipped TEXT NOT NULL DEFAULT '{}',
    dropped INTEGER NOT NULL DEFAULT 0,
    publish TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (repo, number, head_sha)
);
CREATE INDEX IF NOT EXISTS reviews_repo_pr ON reviews (repo, number);
"""


class Store:
    def __init__(self, path: str = ":memory:", clock: Callable[[], float] = time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(reviews)")}
        if "publish" not in cols:
            self._db.execute("ALTER TABLE reviews ADD COLUMN publish TEXT NOT NULL DEFAULT '{}'")

    def close(self) -> None:
        self._db.close()

    def record_delivery(self, delivery_id: str, event: str) -> bool:
        """True if new, False if this delivery was already processed (GitHub redelivery)."""
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO deliveries (id, event, received_at) VALUES (?, ?, ?)",
                (delivery_id, event, self.clock()))
            return cur.rowcount == 1

    def claim_review(self, repo: str, number: int, head_sha: str, delivery_id: str | None,
                     *, retry_failed: bool = True) -> int | None:
        """Create a QUEUED review for this exact commit. Returns its id, or None
        when this head SHA was already reviewed / is in progress. A FAILED review
        of the same SHA may be retried."""
        now = self.clock()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT id, status FROM reviews WHERE repo=? AND number=? AND head_sha=?",
                    (repo, number, head_sha)).fetchone()
                if row is None:
                    cur = self._db.execute(
                        "INSERT INTO reviews (repo, number, head_sha, delivery_id, status, created_at,"
                        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (repo, number, head_sha, delivery_id, ReviewStatus.QUEUED.value, now, now))
                    rid = cur.lastrowid
                elif retry_failed and row["status"] == ReviewStatus.FAILED.value:
                    self._db.execute(
                        "UPDATE reviews SET status=?, delivery_id=?, reason='', updated_at=? WHERE id=?",
                        (ReviewStatus.QUEUED.value, delivery_id, now, row["id"]))
                    rid = row["id"]
                else:
                    rid = None
                self._db.execute("COMMIT")
                return rid
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def set_status(self, review_id: int, status: ReviewStatus, reason: str = "") -> None:
        with self._lock:
            self._db.execute("UPDATE reviews SET status=?, reason=?, updated_at=? WHERE id=?",
                             (status.value, reason, self.clock(), review_id))

    def save_result(self, review_id: int, result: ReviewResult) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE reviews SET status=?, provider=?, summary=?, reason=?, findings=?,"
                " files_reviewed=?, files_skipped=?, dropped=?, updated_at=? WHERE id=?",
                (result.status.value, result.provider, result.summary, result.reason,
                 json.dumps([f.model_dump(mode="json") for f in result.findings]),
                 json.dumps(result.files_reviewed), json.dumps(result.files_skipped),
                 result.dropped, self.clock(), review_id))

    def save_publish(self, review_id: int, publish: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("UPDATE reviews SET publish=?, updated_at=? WHERE id=?",
                             (json.dumps(publish), self.clock(), review_id))

    def superseded(self, review_id: int) -> bool:
        """True when a later commit of the same PR has been claimed for review."""
        row = self._db.execute(
            "SELECT 1 FROM reviews r JOIN reviews me ON me.id=? "
            "WHERE r.repo=me.repo AND r.number=me.number AND r.id>me.id LIMIT 1",
            (review_id,)).fetchone()
        return row is not None

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for k in ("findings", "files_reviewed", "files_skipped", "publish"):
            d[k] = json.loads(d[k])
        return d

    def get(self, review_id: int) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, repo: str | None = None, number: int | None = None,
             status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM reviews WHERE 1=1", []
        if repo:
            q += " AND repo=?"
            args.append(repo)
        if number is not None:
            q += " AND number=?"
            args.append(number)
        if status:
            q += " AND status=?"
            args.append(status)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(limit, 500)))
        return [self._row(r) for r in self._db.execute(q, args).fetchall()]

    def stats(self) -> dict[str, int]:
        rows = self._db.execute("SELECT status, COUNT(*) c FROM reviews GROUP BY status").fetchall()
        return {r["status"]: r["c"] for r in rows}
