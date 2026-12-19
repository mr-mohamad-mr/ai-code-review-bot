"""FastAPI service: GitHub webhook receiver + review records API."""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from urllib.parse import quote

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __version__
from . import dashboard as dash
from .engine import ReviewEngine
from .logs import delivery_context
from .metrics import CONTENT_TYPE as METRICS_CONTENT_TYPE
from .metrics import Metrics, bounded
from .models import PullRequestRef, ReviewResult, ReviewStatus
from .publisher import ReviewPublisher
from .store import Store
from .webhook import SignatureError, decide, verify_signature

log = logging.getLogger(__name__)

MAX_BODY = 25 * 1024 * 1024  # GitHub caps payloads at 25 MB

# Sent on every response. The dashboard is server-rendered HTML with inline CSS
# and no scripts, so CSP can deny everything else. no-referrer matters because
# dashboard links carry ?token=, which must not leak to github.com via Referer.
SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class PayloadTooLarge(Exception):
    pass


async def read_capped(request: Request, limit: int) -> bytes:
    """Read the body, failing as soon as it passes ``limit`` bytes.

    ``await request.body()`` buffers everything first, so a client could make the
    server hold an arbitrarily large body in memory before the size check ran.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise PayloadTooLarge
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise PayloadTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass
class Settings:
    webhook_secret: str = ""
    db_path: str = "reviewbot.db"
    app_id: str | None = None
    private_key: str | None = None
    github_token: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    allowed_repos: list[str] = field(default_factory=list)  # empty = all installations
    publish: bool = True  # False = dry run: review and store, post nothing to GitHub
    dashboard_token: str | None = None  # when set, dashboard/API stats need ?token= or Bearer
    bot_login: str | None = None  # e.g. "my-review-bot[bot]"; tightens comment ownership checks

    @classmethod
    def from_env(cls) -> Settings:
        key = os.environ.get("GITHUB_PRIVATE_KEY")
        key_path = os.environ.get("GITHUB_PRIVATE_KEY_PATH")
        if not key and key_path:
            with open(key_path, encoding="utf-8") as fh:
                key = fh.read()
        repos = [r.strip() for r in os.environ.get("ALLOWED_REPOS", "").split(",") if r.strip()]
        return cls(webhook_secret=os.environ.get("GITHUB_WEBHOOK_SECRET", ""),
                   db_path=os.environ.get("REVIEWBOT_DB", "reviewbot.db"),
                   app_id=os.environ.get("GITHUB_APP_ID"), private_key=key,
                   github_token=os.environ.get("GITHUB_TOKEN"),
                   llm_api_key=os.environ.get("LLM_API_KEY"),
                   llm_base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
                   llm_model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
                   allowed_repos=repos,
                   publish=os.environ.get("REVIEWBOT_DRY_RUN", "").lower() not in ("1", "true", "yes"),
                   dashboard_token=os.environ.get("DASHBOARD_TOKEN") or None,
                   bot_login=os.environ.get("GITHUB_BOT_LOGIN") or None)


async def run_review(engine: ReviewEngine, store: Store, review_id: int, pr: PullRequestRef,
                     publisher: ReviewPublisher | None = None,
                     metrics: Metrics | None = None, delivery: str | None = None) -> None:
    with delivery_context(delivery):
        await _run_review(engine, store, review_id, pr, publisher, metrics)


async def _run_review(engine: ReviewEngine, store: Store, review_id: int, pr: PullRequestRef,
                      publisher: ReviewPublisher | None, metrics: Metrics | None) -> None:
    log.info("review %s started for %s#%s@%s", review_id, pr.full_name, pr.number, pr.head_sha[:7])
    store.set_status(review_id, ReviewStatus.RUNNING)
    check_id = await publisher.start(pr) if publisher else None
    started = time.perf_counter()
    try:
        result = await engine.review(pr)
    except Exception as e:  # never let a background task die silently
        log.exception("review %s failed", review_id)
        reason = f"{type(e).__name__}: {e}"[:500]
        store.set_status(review_id, ReviewStatus.FAILED, reason)
        result = ReviewResult(pr=pr, status=ReviewStatus.FAILED, reason=reason)
    else:
        store.save_result(review_id, result)
    log.info("review %s %s: %d finding(s), %d dropped", review_id, result.status.value,
             len(result.findings), result.dropped)
    if metrics is not None:
        _record_review(metrics, result, time.perf_counter() - started)
    if publisher is None:
        if metrics is not None:
            metrics.publish("skipped")
        return
    try:
        report = await publisher.publish(result, check_id, superseded=store.superseded(review_id))
        store.save_publish(review_id, report.as_dict())
        if metrics is not None:
            metrics.publish("ok")
    except Exception as e:
        log.exception("publishing review %s failed", review_id)
        store.save_publish(review_id, {"error": f"{type(e).__name__}: {e}"[:500]})
        if metrics is not None:
            metrics.publish("error")


def _record_review(metrics: Metrics, result: ReviewResult, seconds: float) -> None:
    provider = bounded(result.provider or "none")
    metrics.reviews.inc(status=bounded(result.status.value, [s.value for s in ReviewStatus]),
                        provider=provider)
    metrics.review_seconds.observe(seconds, provider=provider)
    for f in result.findings:
        metrics.findings.inc(severity=f.severity.value)
    if result.dropped:
        metrics.dropped.inc(result.dropped)


def create_app(settings: Settings, engine: ReviewEngine, store: Store,
               publisher: ReviewPublisher | None = None,
               metrics: Metrics | None = None) -> FastAPI:
    app = FastAPI(title="AI Code Review Bot", version=__version__)
    app.state.settings, app.state.engine, app.state.store = settings, engine, store
    metrics = metrics or Metrics()
    app.state.metrics = metrics
    if not settings.publish:
        publisher = None
    app.state.publisher = publisher

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.post("/webhook", status_code=202)
    async def webhook(request: Request, background: BackgroundTasks):
        delivery = request.headers.get("x-github-delivery", "")
        with delivery_context(delivery or None):
            return await _webhook(request, background, delivery)

    async def _webhook(request: Request, background: BackgroundTasks, delivery: str):
        try:
            body = await read_capped(request, MAX_BODY)
        except PayloadTooLarge:
            metrics.webhook("too_large")
            log.warning("webhook %s rejected: payload over %d bytes", delivery or "-", MAX_BODY)
            raise HTTPException(413, "payload too large") from None
        try:
            verify_signature(settings.webhook_secret, body, request.headers.get("x-hub-signature-256"))
        except SignatureError as e:
            metrics.webhook("unauthorized")
            log.warning("webhook %s rejected: %s", delivery or "-", e)
            raise HTTPException(401, str(e)) from None
        event = request.headers.get("x-github-event", "")
        if not event or not delivery:
            metrics.webhook("bad_request")
            raise HTTPException(400, "missing X-GitHub-Event or X-GitHub-Delivery")
        try:
            payload = json.loads(body)
        except ValueError:
            metrics.webhook("bad_request")
            raise HTTPException(400, "body is not JSON") from None
        if not isinstance(payload, dict):
            metrics.webhook("bad_request")
            raise HTTPException(400, "body must be a JSON object")
        if not store.record_delivery(delivery, event):
            metrics.webhook("duplicate")
            log.info("webhook %s duplicate delivery ignored", delivery)
            return {"status": "duplicate", "delivery": delivery}

        d = decide(event, payload)
        if not d.review or d.pr is None:
            metrics.webhook("ignored")
            log.info("webhook %s ignored: %s", delivery, d.reason)
            return {"status": "ignored", "reason": d.reason}
        if settings.allowed_repos and d.pr.full_name not in settings.allowed_repos:
            metrics.webhook("ignored")
            return {"status": "ignored", "reason": "repository not allowed"}
        rid = store.claim_review(d.pr.full_name, d.pr.number, d.pr.head_sha, delivery)
        if rid is None:
            metrics.webhook("ignored")
            return {"status": "ignored", "reason": "commit already reviewed"}
        metrics.webhook("queued")
        log.info("webhook %s queued review %s for %s#%s", delivery, rid, d.pr.full_name, d.pr.number)
        background.add_task(run_review, engine, store, rid, d.pr, publisher, metrics, delivery)
        return {"status": "queued", "review_id": rid}

    def _auth(request: Request) -> str:
        """Check DASHBOARD_TOKEN (query ?token= or Bearer header); return query suffix for links."""
        tok = request.query_params.get("token")
        bearer = request.headers.get("authorization", "")
        supplied = tok or (bearer[7:] if bearer.lower().startswith("bearer ") else None)
        if not dash.check_token(settings.dashboard_token, supplied):
            raise HTTPException(401, "dashboard token required")
        return f"?token={quote(tok)}" if tok and settings.dashboard_token else ""

    @app.get("/reviews")
    async def list_reviews(request: Request, repo: str | None = None, number: int | None = None,
                           status: str | None = None, limit: int = Query(50, ge=1, le=500)):
        _auth(request)  # review records include findings on private code
        # Rows are already JSON-native (decoded from SQLite JSON columns), so skip
        # FastAPI's per-field jsonable_encoder walk: measured 290 ms -> see PERF.md.
        return JSONResponse({"reviews": store.list(repo, number, status, limit), "stats": store.stats()})

    @app.get("/reviews/{review_id}")
    async def get_review(review_id: int, request: Request):
        _auth(request)
        r = store.get(review_id)
        if r is None:
            raise HTTPException(404, "review not found")
        return r

    def _all():
        return store.list(limit=500)

    @app.get("/metrics")
    async def prometheus_metrics(request: Request):
        _auth(request)  # same DASHBOARD_TOKEN guard; Prometheus sends it as a Bearer token
        return Response(metrics.render(), media_type=METRICS_CONTENT_TYPE)

    @app.get("/api/stats")
    async def api_stats(request: Request):
        _auth(request)
        return dash.compute_stats(_all())

    @app.get("/api/findings")
    async def api_findings(request: Request, severity: str | None = None, repo: str | None = None,
                           limit: int = Query(200, ge=1, le=1000)):
        _auth(request)
        if severity and severity not in dash.SEVERITIES:
            raise HTTPException(422, f"severity must be one of {dash.SEVERITIES}")
        return {"findings": dash.filter_findings(_all(), severity, repo)[:limit]}

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard_page(request: Request):
        q = _auth(request)
        revs = _all()
        return dash.render_dashboard(dash.compute_stats(revs), revs[:20], q)

    @app.get("/dashboard/reviews/{review_id}", response_class=HTMLResponse)
    async def dashboard_review(review_id: int, request: Request):
        q = _auth(request)
        r = store.get(review_id)
        if r is None:
            raise HTTPException(404, "review not found")
        return dash.render_review(r, q)

    @app.get("/dashboard/findings", response_class=HTMLResponse)
    async def dashboard_findings(request: Request, severity: str | None = None, repo: str | None = None):
        q = _auth(request)
        return dash.render_findings(dash.filter_findings(_all(), severity, repo), q)

    return app


def build_default_app() -> FastAPI:  # pragma: no cover - wiring for `uvicorn reviewbot.app:app`
    from .github import GitHubClient
    from .llm import OpenAICompatProvider, default_registry

    s = Settings.from_env()
    gh = GitHubClient(app_id=s.app_id, private_key=s.private_key, token=s.github_token)
    reg = default_registry()
    reg.register("openai", lambda: OpenAICompatProvider(api_key=s.llm_api_key, base_url=s.llm_base_url,
                                                        model=s.llm_model))
    return create_app(s, ReviewEngine(gh, reg), Store(s.db_path),
                      ReviewPublisher(gh, bot_login=s.bot_login))
