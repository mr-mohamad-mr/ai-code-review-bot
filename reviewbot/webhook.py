"""GitHub webhook signature verification and event parsing."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any

from .models import PullRequestRef

REVIEW_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})


class SignatureError(Exception):
    pass


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, header: str | None) -> None:
    """Raise SignatureError unless ``X-Hub-Signature-256`` matches (constant time)."""
    if not secret:
        raise SignatureError("webhook secret not configured")
    if not header or not header.startswith("sha256="):
        raise SignatureError("missing or malformed signature")
    if not hmac.compare_digest(sign(secret, body).encode(), header.strip().encode("utf-8", "replace")):
        raise SignatureError("signature mismatch")


@dataclass(frozen=True)
class EventDecision:
    review: bool
    reason: str
    pr: PullRequestRef | None = None


def decide(event: str, payload: dict[str, Any]) -> EventDecision:
    """Decide whether a webhook delivery should trigger a review."""
    if event == "ping":
        return EventDecision(False, "ping")
    if event != "pull_request":
        return EventDecision(False, f"ignored event {event}")
    action = payload.get("action")
    if action not in REVIEW_ACTIONS:
        return EventDecision(False, f"ignored action {action}")
    try:
        pr = payload["pull_request"]
        repo = payload["repository"]
        ref = PullRequestRef(
            installation_id=(payload.get("installation") or {}).get("id"),
            owner=repo["owner"]["login"],
            repo=repo["name"],
            number=int(pr["number"]),
            head_sha=pr["head"]["sha"],
            base_sha=(pr.get("base") or {}).get("sha"),
            title=pr.get("title") or "",
            body=pr.get("body") or "",
            author=(pr.get("user") or {}).get("login", ""),
            draft=bool(pr.get("draft", False)),
        )
    except (KeyError, TypeError, ValueError) as e:
        return EventDecision(False, f"malformed payload: {e}")
    if pr.get("state", "open") != "open":
        return EventDecision(False, "pull request not open", ref)
    return EventDecision(True, action, ref)
