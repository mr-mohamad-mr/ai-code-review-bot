"""Prometheus metrics with no extra dependency.

Answers the questions an operator asks about the bot:

1. Are webhooks arriving, and how many are rejected (bad signature, bad body)?
2. How many reviews finish, fail or get skipped, and how long do they take per provider?
3. How many findings are produced, by severity?
4. Does publishing to GitHub succeed?

RED signals only, with labels from small fixed sets (outcome, status, provider,
severity). Repo names, PR numbers, delivery ids and error text never become
labels; they stay in logs and the store.

Exposed in the Prometheus text format (version 0.0.4) at ``GET /metrics``.
"""
from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterable

# review durations: heuristic runs take milliseconds, LLM calls take seconds
DEFAULT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)

_LABEL_VALUE_RE = re.compile(r"^[a-z0-9_.-]{1,32}$")
MAX_SERIES_PER_METRIC = 50  # hard cap so a bad label can never explode cardinality
OTHER = "other"


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt(x: float) -> str:
    if math.isinf(x):
        return "+Inf" if x > 0 else "-Inf"
    if float(x).is_integer():
        return str(int(x))
    return repr(float(x))


def bounded(value: str | None, allowed: Iterable[str] | None = None) -> str:
    """Map a label value onto a small fixed set; anything unexpected becomes ``other``."""
    v = (value or "").strip().lower()
    if allowed is not None:
        return v if v in set(allowed) else OTHER
    return v if _LABEL_VALUE_RE.match(v) else OTHER


class _Metric:
    kind = ""

    def __init__(self, name: str, help_: str, labels: tuple[str, ...] = ()):
        self.name, self.help, self.labels = name, help_, labels
        self._lock = threading.Lock()

    def _key(self, values: dict[str, str]) -> tuple[str, ...]:
        if set(values) != set(self.labels):
            raise ValueError(f"{self.name}: expected labels {self.labels}, got {tuple(values)}")
        return tuple(str(values[k]) for k in self.labels)

    def _labelstr(self, key: tuple[str, ...], extra: tuple[tuple[str, str], ...] = ()) -> str:
        pairs = list(zip(self.labels, key, strict=True)) + list(extra)
        if not pairs:
            return ""
        return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in pairs) + "}"


class Counter(_Metric):
    kind = "counter"

    def __init__(self, name: str, help_: str, labels: tuple[str, ...] = ()):
        super().__init__(name, help_, labels)
        self._values: dict[tuple[str, ...], float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("counters only go up")
        key = self._key(labels)
        with self._lock:
            if key not in self._values and len(self._values) >= MAX_SERIES_PER_METRIC:
                key = tuple(OTHER for _ in key)
            self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, **labels: str) -> float:
        return self._values.get(self._key(labels), 0.0)

    def samples(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        return [f"{self.name}{self._labelstr(k)} {_fmt(v)}" for k, v in items]


class Histogram(_Metric):
    kind = "histogram"

    def __init__(self, name: str, help_: str, labels: tuple[str, ...] = (),
                 buckets: tuple[float, ...] = DEFAULT_BUCKETS):
        super().__init__(name, help_, labels)
        if list(buckets) != sorted(buckets) or len(set(buckets)) != len(buckets):
            raise ValueError("buckets must be strictly increasing")
        self.buckets = (*buckets, math.inf)
        self._counts: dict[tuple[str, ...], list[int]] = {}
        self._sums: dict[tuple[str, ...], float] = {}

    def observe(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            if key not in self._counts and len(self._counts) >= MAX_SERIES_PER_METRIC:
                key = tuple(OTHER for _ in key)
            counts = self._counts.setdefault(key, [0] * len(self.buckets))
            for i, upper in enumerate(self.buckets):
                if value <= upper:
                    counts[i] += 1
                    break
            self._sums[key] = self._sums.get(key, 0.0) + value

    def count(self, **labels: str) -> int:
        return sum(self._counts.get(self._key(labels), []))

    def samples(self) -> list[str]:
        out: list[str] = []
        with self._lock:
            items = sorted(self._counts.items())
            sums = dict(self._sums)
        for key, counts in items:
            running = 0
            for upper, c in zip(self.buckets, counts, strict=True):
                running += c
                out.append(f"{self.name}_bucket{self._labelstr(key, (('le', _fmt(upper)),))} {running}")
            out.append(f"{self.name}_sum{self._labelstr(key)} {_fmt(sums[key])}")
            out.append(f"{self.name}_count{self._labelstr(key)} {running}")
        return out


class Metrics:
    """All metrics the service exposes. One instance per app (tests get a fresh one)."""

    WEBHOOK_OUTCOMES = ("queued", "duplicate", "ignored", "unauthorized", "bad_request", "too_large")
    PUBLISH_OUTCOMES = ("ok", "error", "skipped")

    def __init__(self) -> None:
        self.webhooks = Counter("reviewbot_webhook_deliveries_total",
                                "Webhook deliveries by outcome.", ("outcome",))
        self.reviews = Counter("reviewbot_reviews_total",
                               "Finished reviews by status and provider.", ("status", "provider"))
        self.review_seconds = Histogram("reviewbot_review_duration_seconds",
                                        "Time spent in the review engine.", ("provider",))
        self.findings = Counter("reviewbot_findings_total",
                                "Findings kept after validation, by severity.", ("severity",))
        self.dropped = Counter("reviewbot_findings_dropped_total",
                               "Findings discarded by validation (wrong line, duplicate, below floor).")
        self.publishes = Counter("reviewbot_publish_total",
                                 "Attempts to post a review to GitHub, by outcome.", ("outcome",))
        self._all: list[_Metric] = [self.webhooks, self.reviews, self.review_seconds,
                                    self.findings, self.dropped, self.publishes]

    def webhook(self, outcome: str) -> None:
        self.webhooks.inc(outcome=bounded(outcome, self.WEBHOOK_OUTCOMES))

    def publish(self, outcome: str) -> None:
        self.publishes.inc(outcome=bounded(outcome, self.PUBLISH_OUTCOMES))

    def render(self) -> str:
        lines: list[str] = []
        for m in self._all:
            lines.append(f"# HELP {m.name} {m.help}")
            lines.append(f"# TYPE {m.name} {m.kind}")
            lines.extend(m.samples())
        return "\n".join(lines) + "\n"


CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
