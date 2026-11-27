"""Stage 4: demo data, end-to-end flow (webhook -> engine -> publisher -> dashboard), repo hygiene."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from reviewbot import dashboard as dash
from reviewbot.__main__ import main
from reviewbot.app import Settings, create_app
from reviewbot.demo import seed_demo
from reviewbot.engine import ReviewEngine
from reviewbot.github import GitHubClient
from reviewbot.llm import default_registry
from reviewbot.publisher import ReviewPublisher
from reviewbot.store import Store
from tests.conftest import load_json
from tests.fake_github import FakeGitHub
from tests.test_app import SECRET, post

ROOT = Path(__file__).parent.parent


def test_seed_demo_is_labelled_and_idempotent():
    s = Store()
    n = seed_demo(s)
    assert n == 8 and len(s.list(limit=500)) == 8
    assert seed_demo(s) == 0
    assert all(r["repo"].startswith("demo/") for r in s.list(limit=500))
    done = [r for r in s.list(limit=500) if r["status"] == "done"]
    assert done and all(r["summary"].startswith("[demo data]") for r in done if r["findings"])


def test_demo_stats_numbers():
    s = Store()
    seed_demo(s)
    st = dash.compute_stats(s.list(limit=500))
    assert st["reviews"] == 8 and st["findings"] == 10
    assert st["by_severity"] == {"critical": 1, "major": 4, "minor": 4, "info": 1}
    assert st["providers"]["openai"]["failed"] == 1
    assert st["publish"]["errors"] == 1
    assert set(st["by_repo"]) == {"demo/storefront", "demo/api-gateway", "demo/docs-site"}


def test_seed_demo_cli_and_dashboard_renders(tmp_path, capsys):
    db = tmp_path / "d.db"
    assert main(["seed-demo", "--db", str(db)]) == 0
    assert "seeded 8" in capsys.readouterr().out
    assert main(["seed-demo", "--db", str(db)]) == 0
    assert "seeded 0" in capsys.readouterr().out
    c = TestClient(create_app(Settings(), ReviewEngine(None, default_registry()), Store(str(db))))
    html = c.get("/dashboard").text
    assert "demo/storefront" in html and "demo/api-gateway" in html
    assert c.get("/api/stats").json()["reviews"] == 8


def test_end_to_end_two_pushes_then_dashboard(pr_payload):
    fake = FakeGitHub(load_json("pr_files.json"))
    gh = GitHubClient(token="t", transport=fake.transport)
    store = Store()
    c = TestClient(create_app(Settings(webhook_secret=SECRET, dashboard_token="tok"),
                              ReviewEngine(gh, default_registry()), store, ReviewPublisher(gh)))
    r1 = post(c, pr_payload, delivery="e1").json()
    assert r1["status"] == "queued"
    posted_first = len(fake.review_comments)
    assert posted_first == 4 and len(fake.check_runs) == 1
    # new push, same diff content: nothing is commented twice
    pr_payload["action"] = "synchronize"
    pr_payload["pull_request"]["head"]["sha"] = "def456"
    r2 = post(c, pr_payload, delivery="e2").json()
    assert r2["status"] == "queued"
    assert len(fake.review_comments) == posted_first
    assert len(fake.check_runs) == 2
    assert c.get("/api/stats").status_code == 401  # token required
    stats = c.get("/api/stats", params={"token": "tok"}).json()
    assert stats["reviews"] == 2 and stats["publish"]["posted"] == 4 and stats["publish"]["duplicates"] == 4
    assert "octo/demo" in c.get("/dashboard", params={"token": "tok"}).text
    assert c.get("/healthz").status_code == 200  # stays open for container healthchecks


def test_env_vars_documented_in_readme():
    readme = (ROOT / "README.md").read_text()
    src = (ROOT / "reviewbot" / "app.py").read_text()
    for var in sorted(set(re.findall(r'environ\.get\("([A-Z_]+)"', src))):
        assert var in readme, f"{var} missing from README env table"


def test_container_files_sane():
    df = (ROOT / "Dockerfile").read_text()
    assert "USER bot" in df and "HEALTHCHECK" in df and "/healthz" in df
    ign = (ROOT / ".dockerignore").read_text()
    assert ".env" in ign and "*.pem" in ign
    assert "*.pem" in (ROOT / ".gitignore").read_text()
    assert not (ROOT / ".env").exists()
