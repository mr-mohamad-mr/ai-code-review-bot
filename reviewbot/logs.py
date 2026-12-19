"""Structured logging: one JSON object per line, correlated by webhook delivery.

Every log line emitted while a delivery is being handled (including the
background review it queues) carries ``delivery_id``, so one GitHub
redelivery can be traced end to end with ``jq 'select(.delivery_id=="…")'``.

Enable with ``LOG_FORMAT=json`` (default stays human-readable text). Secrets are
never passed to the logger: callers log ids, counts and outcomes only.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import time
from collections.abc import Iterator

_delivery: contextvars.ContextVar[str | None] = contextvars.ContextVar("delivery_id", default=None)

# LogRecord attributes that are plumbing, not user-supplied context.
_STD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


def current_delivery() -> str | None:
    return _delivery.get()


@contextlib.contextmanager
def delivery_context(delivery_id: str | None) -> Iterator[None]:
    token = _delivery.set(delivery_id)
    try:
        yield
    finally:
        _delivery.reset(token)


class DeliveryFilter(logging.Filter):
    """Stamp ``record.delivery_id`` so text formatters can use it too."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "delivery_id"):
            record.delivery_id = _delivery.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
            "delivery_id": getattr(record, "delivery_id", None) or _delivery.get(),
        }
        for k, v in vars(record).items():  # structured extras: log.info("…", extra={...})
            if k not in _STD and k not in out and not k.startswith("_"):
                out[k] = v if isinstance(v, (str, int, float, bool, type(None))) else repr(v)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def configure(fmt: str | None = None, level: str | None = None) -> None:  # pragma: no cover - process wiring
    fmt = (fmt or os.environ.get("LOG_FORMAT", "text")).lower()
    handler = logging.StreamHandler()
    handler.addFilter(DeliveryFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s [%(delivery_id)s] %(message)s"))
    root = logging.getLogger("reviewbot")
    root.handlers[:] = [handler]
    root.setLevel((level or os.environ.get("LOG_LEVEL", "INFO")).upper())
    root.propagate = False
