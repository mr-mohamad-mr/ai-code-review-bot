import json

import pytest
from fastapi.testclient import TestClient

from reviewbot.app import Settings, create_app
from reviewbot.engine import ReviewEngine
from reviewbot.llm import default_registry
from reviewbot.store import Store
from reviewbot.webhook import sign
from tests.conftest import FakeSource

SECRET = "whsec"


class Boom:
    async def get_file(self, *a, **k):
        raise RuntimeError("github down")

    async def pr_file_diffs(self, *a, **k):
        return []


@pytest.fixture
def make_client():
    def _make(source=None, **settings):
        store = Store()
        app = create_app(Settings(webhook_secret=SECRET, **settings),
                         ReviewEngine(source or FakeSource(), default_registry()), store)
        return TestClient(app), store
    return _make


def post(client, payload, event="pull_request", delivery="d-1", secret=SECRET, sig=None):
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery,
               "X-Hub-Signature-256": sig or sign(secret, body), "Content-Type": "application/json"}
    return client.post("/webhook", content=body, headers=headers)


def test_health(make_client):
    c, _ = make_client()
    assert c.get("/healthz").json() == {"ok": True}


def test_bad_signature_401(make_client, pr_payload):
    c, store = make_client()
    assert post(c, pr_payload, secret="wrong").status_code == 401
    assert store.list() == []


def test_missing_headers_400(make_client):
    c, _ = make_client()
    body = b"{}"
    r = c.post("/webhook", content=body, headers={"X-Hub-Signature-256": sign(SECRET, body)})
    assert r.status_code == 400


def test_non_json_400(make_client):
    c, _ = make_client()
    body = b"not json"
    r = c.post("/webhook", content=body, headers={"X-GitHub-Event": "pull_request",
                                                   "X-GitHub-Delivery": "x",
                                                   "X-Hub-Signature-256": sign(SECRET, body)})
    assert r.status_code == 400


def test_pr_opened_runs_review(make_client, pr_payload):
    c, _store = make_client()
    r = post(c, pr_payload)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    rid = r.json()["review_id"]
    review = c.get(f"/reviews/{rid}").json()  # background task finished inside TestClient
    assert review["status"] == "done" and review["repo"] == "octo/demo" and review["head_sha"] == "abc123"
    assert len(review["findings"]) == 4 and review["provider"] == "heuristic"
    listing = c.get("/reviews", params={"repo": "octo/demo"}).json()
    assert listing["stats"] == {"done": 1} and len(listing["reviews"]) == 1


def test_redelivery_is_duplicate(make_client, pr_payload):
    c, store = make_client()
    post(c, pr_payload, delivery="same")
    assert post(c, pr_payload, delivery="same").json()["status"] == "duplicate"
    assert len(store.list()) == 1


def test_same_commit_new_delivery_not_rereviewed(make_client, pr_payload):
    c, _store = make_client()
    post(c, pr_payload, delivery="a")
    pr_payload["action"] = "synchronize"
    r = post(c, pr_payload, delivery="b").json()
    assert r == {"status": "ignored", "reason": "commit already reviewed"}
    pr_payload["pull_request"]["head"]["sha"] = "new"
    assert post(c, pr_payload, delivery="c").json()["status"] == "queued"


def test_ignored_events(make_client, pr_payload):
    c, store = make_client()
    assert post(c, {"zen": "hi"}, event="ping", delivery="p").json() == {"status": "ignored", "reason": "ping"}
    pr_payload["action"] = "closed"
    assert post(c, pr_payload, delivery="q").json()["status"] == "ignored"
    assert store.list() == []


def test_allowed_repos(make_client, pr_payload):
    c, _store = make_client(allowed_repos=["someone/else"])
    assert post(c, pr_payload).json() == {"status": "ignored", "reason": "repository not allowed"}


def test_engine_crash_recorded_as_failed(make_client, pr_payload):
    c, _store = make_client(source=Boom())
    rid = post(c, pr_payload).json()["review_id"]
    row = c.get(f"/reviews/{rid}").json()
    assert row["status"] == "failed" and "github down" in row["reason"]


def test_review_404(make_client):
    c, _ = make_client()
    assert c.get("/reviews/12345").status_code == 404


# ---- stage 2: publishing from the webhook path ------------------------------------

from reviewbot.github import GitHubClient  # noqa: E402
from reviewbot.publisher import ReviewPublisher  # noqa: E402
from tests.conftest import load_json  # noqa: E402
from tests.fake_github import FakeGitHub  # noqa: E402


def published_client(publish=True, **fake_kw):
    fake = FakeGitHub(load_json("pr_files.json"), **fake_kw)
    gh = GitHubClient(token="t", transport=fake.transport)
    store = Store()
    app = create_app(Settings(webhook_secret=SECRET, publish=publish), ReviewEngine(gh, default_registry()),
                     store, ReviewPublisher(gh))
    return TestClient(app), store, fake


def test_webhook_review_is_published(pr_payload):
    c, _store, fake = published_client()
    rid = post(c, pr_payload).json()["review_id"]
    row = c.get(f"/reviews/{rid}").json()
    assert row["status"] == "done" and row["publish"]["posted"] == 4
    assert row["publish"]["conclusion"] == "failure" and row["publish"]["check_run_id"]
    assert len(fake.reviews) == 1 and len(fake.issue_comments) == 1


def test_dry_run_posts_nothing(pr_payload):
    c, _store, fake = published_client(publish=False)
    rid = post(c, pr_payload).json()["review_id"]
    assert c.get(f"/reviews/{rid}").json()["publish"] == {}
    assert fake.requests and all(m == "GET" for m, _ in fake.requests)


def test_publish_error_is_recorded_not_raised(pr_payload):
    c, _store, fake = published_client()
    fake.review_status = 500
    rid = post(c, pr_payload).json()["review_id"]
    row = c.get(f"/reviews/{rid}").json()
    assert row["status"] == "done" and "GitHubError" in row["publish"]["error"]


def test_engine_crash_still_completes_check_run(pr_payload):
    fake = FakeGitHub([])
    gh = GitHubClient(token="t", transport=fake.transport)
    app = create_app(Settings(webhook_secret=SECRET), ReviewEngine(Boom(), default_registry()), Store(),
                     ReviewPublisher(gh))
    c = TestClient(app)
    rid = post(c, pr_payload).json()["review_id"]
    assert c.get(f"/reviews/{rid}").json()["status"] == "failed"
    [run] = fake.check_runs.values()
    assert run["status"] == "completed" and run["conclusion"] == "neutral"


def test_oversized_payload_is_413(make_client):
    from reviewbot.app import MAX_BODY
    client, _ = make_client()
    r = client.post("/webhook", content=b"x" * (MAX_BODY + 1), headers={
        "X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "big"})
    assert r.status_code == 413


def test_json_array_body_is_400_and_not_recorded_as_delivery(make_client):
    client, store = make_client()
    body = b"[1, 2]"
    r = client.post("/webhook", content=body, headers={
        "X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "arr", "X-Hub-Signature-256": sign(SECRET, body)})
    assert r.status_code == 400
    assert store.record_delivery("arr", "pull_request") is True  # nothing was recorded by the failed attempt


def test_settings_from_env_reads_key_file_and_parses_lists_and_flags(monkeypatch, tmp_path):
    for k in ("GITHUB_PRIVATE_KEY", "DASHBOARD_TOKEN", "GITHUB_BOT_LOGIN", "REVIEWBOT_DRY_RUN"):
        monkeypatch.delenv(k, raising=False)
    key = tmp_path / "app.pem"
    key.write_text("-----BEGIN KEY-----\nabc\n-----END KEY-----\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_PRIVATE_KEY_PATH", str(key))
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s3")
    monkeypatch.setenv("ALLOWED_REPOS", " a/b , ,c/d,")
    monkeypatch.setenv("REVIEWBOT_DRY_RUN", "YES")
    monkeypatch.setenv("DASHBOARD_TOKEN", "")
    s = Settings.from_env()
    assert s.private_key.startswith("-----BEGIN KEY-----")
    assert s.webhook_secret == "s3"
    assert s.allowed_repos == ["a/b", "c/d"]
    assert s.publish is False
    assert s.dashboard_token is None and s.bot_login is None


def test_settings_from_env_inline_key_wins_over_path_and_defaults_publish(monkeypatch):
    monkeypatch.setenv("GITHUB_PRIVATE_KEY", "inline")
    monkeypatch.setenv("GITHUB_PRIVATE_KEY_PATH", "/does/not/exist")
    monkeypatch.delenv("REVIEWBOT_DRY_RUN", raising=False)
    s = Settings.from_env()
    assert s.private_key == "inline" and s.publish is True
