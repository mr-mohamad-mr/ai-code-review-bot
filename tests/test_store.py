import threading

from reviewbot.models import Finding, PullRequestRef, ReviewResult, ReviewStatus
from reviewbot.store import Store

PR = PullRequestRef(owner="o", repo="r", number=1, head_sha="s1")


def test_delivery_idempotent():
    s = Store()
    assert s.record_delivery("d1", "pull_request") is True
    assert s.record_delivery("d1", "pull_request") is False
    assert s.record_delivery("d2", "pull_request") is True


def test_claim_once_per_commit():
    s = Store()
    rid = s.claim_review("o/r", 1, "s1", "d1")
    assert rid is not None
    assert s.claim_review("o/r", 1, "s1", "d2") is None
    assert s.claim_review("o/r", 1, "s2", "d3") not in (None, rid)


def test_failed_review_can_be_retried():
    s = Store()
    rid = s.claim_review("o/r", 1, "s1", "d1")
    s.set_status(rid, ReviewStatus.FAILED, "boom")
    assert s.claim_review("o/r", 1, "s1", "d2") == rid
    row = s.get(rid)
    assert row["status"] == "queued" and row["reason"] == "" and row["delivery_id"] == "d2"
    assert s.claim_review("o/r", 1, "s1", "d3", retry_failed=False) is None


def test_save_and_read_result():
    s = Store()
    rid = s.claim_review("o/r", 1, "s1", "d1")
    res = ReviewResult(pr=PR, status=ReviewStatus.DONE, provider="heuristic", summary="1 finding",
                       findings=[Finding(path="a.py", line=3, message="m", severity="major")],
                       files_reviewed=["a.py"], files_skipped={"b.lock": "excluded"}, dropped=2)
    s.save_result(rid, res)
    row = s.get(rid)
    assert row["status"] == "done" and row["findings"][0]["severity"] == "major"
    assert row["files_skipped"] == {"b.lock": "excluded"} and row["dropped"] == 2
    assert s.get(999) is None


def test_list_filters_and_stats():
    s = Store()
    a = s.claim_review("o/r", 1, "s1", None)
    s.claim_review("o/r", 2, "s1", None)
    s.claim_review("x/y", 1, "s1", None)
    s.set_status(a, ReviewStatus.DONE)
    assert len(s.list()) == 3
    assert [r["number"] for r in s.list(repo="o/r")] == [2, 1]
    assert len(s.list(repo="o/r", number=1)) == 1
    assert len(s.list(status="queued")) == 2
    assert s.stats() == {"done": 1, "queued": 2}


def test_concurrent_claims_single_winner(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    wins = []
    barrier = threading.Barrier(8)

    def go(i):
        barrier.wait()
        rid = s.claim_review("o/r", 1, "same", f"d{i}")
        if rid is not None:
            wins.append(rid)

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(wins) == 1
    s.close()


def test_publish_column_roundtrip_and_superseded():
    s = Store()
    a = s.claim_review("o/r", 1, "sha1", "d1")
    assert s.get(a)["publish"] == {} and not s.superseded(a)
    s.save_publish(a, {"posted": 3})
    assert s.get(a)["publish"] == {"posted": 3}
    b = s.claim_review("o/r", 1, "sha2", "d2")
    other = s.claim_review("o/r", 2, "sha9", "d3")
    assert s.superseded(a) and not s.superseded(b) and not s.superseded(other)


def test_migrates_stage1_database(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL,
        number INTEGER NOT NULL, head_sha TEXT NOT NULL, delivery_id TEXT, status TEXT NOT NULL,
        provider TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
        findings TEXT NOT NULL DEFAULT '[]', files_reviewed TEXT NOT NULL DEFAULT '[]',
        files_skipped TEXT NOT NULL DEFAULT '{}', dropped INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (repo, number, head_sha));
        INSERT INTO reviews (repo, number, head_sha, status, created_at, updated_at)
        VALUES ('o/r', 1, 'old', 'done', 1, 1);""")
    db.close()
    s = Store(str(path))
    assert s.get(1)["publish"] == {}
    s.save_publish(1, {"posted": 1})
    assert s.get(1)["publish"] == {"posted": 1}
    s.close()


def test_claim_review_rolls_back_and_releases_lock_on_error():
    import sqlite3

    import pytest

    s = Store()
    real = s._db

    class Flaky:
        """Proxy that fails the INSERT but passes everything else through."""

        def execute(self, sql, *a):
            if sql.startswith("INSERT INTO reviews"):
                raise sqlite3.OperationalError("disk I/O error")
            return real.execute(sql, *a)

    s._db = Flaky()
    with pytest.raises(sqlite3.OperationalError):
        s.claim_review("o/r", 1, "s1", "d1")
    s._db = real
    assert not real.in_transaction              # ROLLBACK ran, no dangling BEGIN IMMEDIATE
    assert s.claim_review("o/r", 1, "s1", "d2") is not None   # store still usable
