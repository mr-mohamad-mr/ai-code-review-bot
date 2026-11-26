import pytest
from fastapi.testclient import TestClient

from reviewbot import dashboard as dash
from reviewbot.app import Settings, create_app
from reviewbot.engine import ReviewEngine
from reviewbot.llm import default_registry
from reviewbot.models import Finding, PullRequestRef, ReviewResult, ReviewStatus
from reviewbot.store import Store
from tests.conftest import FakeSource


def seed(store, repo, n, sha, findings, provider="heuristic", status=ReviewStatus.DONE, publish=None,
         dur=2.0, t=1_700_000_000.0):
    t0 = [t]
    store.clock = lambda: t0[0]
    rid = store.claim_review(repo, n, sha, None)
    t0[0] = t + dur
    owner, name = repo.split("/")
    pr = PullRequestRef(owner=owner, repo=name, number=n, head_sha=sha)
    store.save_result(rid, ReviewResult(pr=pr, status=status, provider=provider, summary="sum",
                                        findings=findings))
    if publish:
        store.save_publish(rid, publish)
    return rid


def F(sev, msg="m", path="a.py", line=1, cat="bug"):
    return Finding(path=path, line=line, severity=sev, message=msg, category=cat)


@pytest.fixture
def store():
    s = Store()
    seed(s, "o/a", 1, "a" * 40, [F("critical"), F("minor", "x"), F("minor", "y", line=2)],
         publish={"posted": 3, "duplicates": 1, "resolved": 0})
    seed(s, "o/a", 2, "b" * 40, [F("major", cat="style")], provider="openai", dur=4.0,
         publish={"posted": 1, "errors": ["boom"]}, t=1_700_100_000.0)
    seed(s, "o/b", 3, "c" * 40, [], provider="openai", status=ReviewStatus.FAILED, t=1_700_100_000.0)
    return s


def client(store, **kw):
    app = create_app(Settings(**kw), ReviewEngine(FakeSource(), default_registry()), store)
    return TestClient(app)


def test_stats_math(store):
    s = dash.compute_stats(store.list(limit=500))
    assert s["reviews"] == 3 and s["findings"] == 4
    assert s["by_severity"] == {"critical": 1, "major": 1, "minor": 2, "info": 0}
    assert s["by_repo"]["o/a"]["findings"] == 4 and s["by_repo"]["o/a"]["minor"] == 2
    assert s["by_repo"]["o/b"]["reviews"] == 1
    assert s["by_status"] == {"done": 2, "failed": 1}
    assert s["publish"] == {"posted": 4, "duplicates": 1, "resolved": 0, "errors": 1, "unanchored": 0}
    h, o = s["providers"]["heuristic"], s["providers"]["openai"]
    assert h["avg_seconds"] == 2.0 and h["failure_rate"] == 0.0
    assert o["reviews"] == 2 and o["failed"] == 1 and o["failure_rate"] == 0.5 and o["avg_seconds"] == 4.0
    assert s["by_day"] == {"2023-11-14": 1, "2023-11-16": 2}
    assert s["by_category"] == {"bug": 3, "style": 1}


def test_stats_empty():
    s = dash.compute_stats([])
    assert s["reviews"] == 0 and s["providers"] == {} and sum(s["by_severity"].values()) == 0


def test_filter_findings(store):
    revs = store.list(limit=500)
    assert len(dash.filter_findings(revs)) == 4
    assert len(dash.filter_findings(revs, severity="minor")) == 2
    only = dash.filter_findings(revs, repo="o/b")
    assert only == []
    f = dash.filter_findings(revs, severity="major", repo="o/a")[0]
    assert f["url"] == "https://github.com/o/a/pull/2" and f["number"] == 2


def test_api_endpoints(store):
    c = client(store)
    assert c.get("/api/stats").json()["findings"] == 4
    assert len(c.get("/api/findings?severity=critical").json()["findings"]) == 1
    assert len(c.get("/api/findings?repo=o/a&limit=2").json()["findings"]) == 2
    assert c.get("/api/findings?severity=bogus").status_code == 422


def test_dashboard_html_numbers(store):
    html = client(store).get("/dashboard").text
    assert "<b>3</b>reviews" in html and "<b>4</b>findings" in html
    assert "<b>4</b>comments posted" in html and "50.0%" in html
    assert "o/a" in html and "/dashboard/reviews/1" in html and "https://github.com/o/b/pull/3" in html


def test_review_detail_and_404(store):
    c = client(store)
    html = c.get("/dashboard/reviews/1").text
    assert "Review #1" in html and "a.py:1" in html and html.index("critical") < html.index("minor")
    assert c.get("/dashboard/reviews/99").status_code == 404


def test_xss_escaped():
    s = Store()
    evil = "<script>alert(1)</script>"
    seed(s, "o/<img src=x>", 1, "d" * 40, [F("major", evil, path="<b>.py")], provider="<i>p</i>")
    c = client(s)
    for url in ("/dashboard", "/dashboard/reviews/1", "/dashboard/findings"):
        t = c.get(url).text
        assert "<script>alert" not in t and "<img src=x>" not in t and "<i>p</i>" not in t, url
    assert "&lt;script&gt;" in c.get("/dashboard/reviews/1").text


def test_auth(store):
    c = client(store, dashboard_token="s3cret")
    for u in ("/dashboard", "/api/stats", "/api/findings", "/dashboard/reviews/1", "/dashboard/findings"):
        assert c.get(u).status_code == 401, u
        assert c.get(u + "?token=wrong").status_code == 401
    assert c.get("/dashboard?token=s3cret").status_code == 200
    assert c.get("/api/stats", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    html = c.get("/dashboard?token=s3cret").text
    assert "/dashboard/reviews/1?token=s3cret" in html
    assert c.get("/healthz").status_code == 200  # health stays open


def test_no_token_configured_open(store):
    assert client(store).get("/dashboard").status_code == 200


def test_findings_page_filter(store):
    t = client(store).get("/dashboard/findings?severity=critical").text
    assert "o/a#1" in t and "o/a#2" not in t
