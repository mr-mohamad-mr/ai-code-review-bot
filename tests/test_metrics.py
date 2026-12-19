"""Prometheus /metrics: exposition format, bounded labels, and the numbers the webhook flow produces."""
import re

import pytest
from fastapi.testclient import TestClient

from reviewbot.app import Settings, create_app
from reviewbot.engine import ReviewEngine
from reviewbot.llm import default_registry
from reviewbot.metrics import MAX_SERIES_PER_METRIC, OTHER, Counter, Histogram, Metrics, bounded
from reviewbot.store import Store
from tests.conftest import FakeSource
from tests.test_app import SECRET, post

SAMPLE_RE = re.compile(r'^[a-z_:][a-z0-9_:]*(\{([a-z_]+="[^"\\]*(\\.[^"\\]*)*",?)*\})? -?[0-9.e+Inf-]+$')


def parse(text):
    """Return {sample_name_with_labels: value}; assert every line is valid exposition format."""
    out = {}
    for line in text.splitlines():
        if line.startswith("# HELP ") or line.startswith("# TYPE "):
            continue
        assert SAMPLE_RE.match(line), line
        name, value = line.rsplit(" ", 1)
        out[name] = float(value)
    return out


@pytest.fixture
def client():
    m = Metrics()
    app = create_app(Settings(webhook_secret=SECRET), ReviewEngine(FakeSource(), default_registry()),
                     Store(), metrics=m)
    return TestClient(app), m


def test_metrics_endpoint_format_and_types(client):
    c, _ = client
    r = c.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    for name, kind in [("reviewbot_webhook_deliveries_total", "counter"),
                       ("reviewbot_reviews_total", "counter"),
                       ("reviewbot_review_duration_seconds", "histogram"),
                       ("reviewbot_findings_total", "counter"),
                       ("reviewbot_publish_total", "counter")]:
        assert f"# TYPE {name} {kind}" in r.text
    parse(r.text)


def test_webhook_flow_is_counted(client, pr_payload):
    c, _m = client
    assert post(c, pr_payload, delivery="a").json()["status"] == "queued"
    assert post(c, pr_payload, delivery="a").json()["status"] == "duplicate"
    assert post(c, pr_payload, delivery="b").json()["status"] == "ignored"  # same commit
    assert post(c, pr_payload, delivery="c", secret="wrong").status_code == 401
    s = parse(c.get("/metrics").text)
    assert s['reviewbot_webhook_deliveries_total{outcome="queued"}'] == 1
    assert s['reviewbot_webhook_deliveries_total{outcome="duplicate"}'] == 1
    assert s['reviewbot_webhook_deliveries_total{outcome="ignored"}'] == 1
    assert s['reviewbot_webhook_deliveries_total{outcome="unauthorized"}'] == 1
    # the queued review ran in the background (TestClient waits for it)
    assert s['reviewbot_reviews_total{status="done",provider="heuristic"}'] == 1
    assert s['reviewbot_review_duration_seconds_count{provider="heuristic"}'] == 1
    assert s['reviewbot_review_duration_seconds_bucket{provider="heuristic",le="+Inf"}'] == 1
    # findings counted by severity match what was stored
    stored = c.get("/reviews").json()["reviews"][0]["findings"]
    total = sum(v for k, v in s.items() if k.startswith("reviewbot_findings_total{"))
    assert total == len(stored) > 0
    # no publisher configured: counted as skipped, never as ok
    assert s['reviewbot_publish_total{outcome="skipped"}'] == 1


def test_metrics_respects_dashboard_token():
    app = create_app(Settings(webhook_secret=SECRET, dashboard_token="t0k"),
                     ReviewEngine(FakeSource(), default_registry()), Store())
    c = TestClient(app)
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers={"Authorization": "Bearer t0k"}).status_code == 200


def test_bounded_labels():
    assert bounded("Heuristic") == "heuristic"
    assert bounded("acme/repo#12 with spaces") == OTHER
    assert bounded("x" * 40) == OTHER
    assert bounded("weird", ["ok", "error"]) == OTHER
    m = Metrics()
    m.webhook("something-new")
    assert m.webhooks.value(outcome=OTHER) == 1


def test_counter_series_are_capped():
    c = Counter("t_total", "t", ("k",))
    for i in range(MAX_SERIES_PER_METRIC + 25):
        c.inc(k=f"v{i}")
    assert len(c.samples()) == MAX_SERIES_PER_METRIC + 1  # cap + one overflow series
    assert c.value(k=OTHER) == 25


def test_counter_rejects_negative_and_wrong_labels():
    c = Counter("t_total", "t", ("k",))
    with pytest.raises(ValueError):
        c.inc(-1, k="a")
    with pytest.raises(ValueError):
        c.inc(nope="a")


def test_histogram_buckets_are_cumulative():
    h = Histogram("t_seconds", "t", ("p",), buckets=(0.1, 1.0))
    for v in (0.05, 0.5, 0.5, 5.0):
        h.observe(v, p="x")
    s = parse("\n".join(h.samples()))
    assert s['t_seconds_bucket{p="x",le="0.1"}'] == 1
    assert s['t_seconds_bucket{p="x",le="1"}'] == 3
    assert s['t_seconds_bucket{p="x",le="+Inf"}'] == 4
    assert s['t_seconds_count{p="x"}'] == 4
    assert s['t_seconds_sum{p="x"}'] == pytest.approx(6.05)
    with pytest.raises(ValueError):
        Histogram("bad", "b", buckets=(1.0, 0.5))


def test_label_values_are_escaped():
    c = Counter("t_total", "t", ("k",))
    c.inc(k='a"b\\c\nd')
    assert c.samples() == ['t_total{k="a\\"b\\\\c\\nd"} 1']
