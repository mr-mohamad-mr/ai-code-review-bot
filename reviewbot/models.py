"""Core domain models shared across the bot."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, field_validator


class Severity(str, Enum):
    INFO = "info"
    MINOR = "minor"
    MAJOR = "major"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _RANK[self]

    @classmethod
    def parse(cls, value: str) -> "Severity":
        v = (value or "").strip().lower()
        aliases = {"low": "minor", "medium": "major", "high": "critical", "warning": "minor",
                   "error": "major", "blocker": "critical", "nit": "info", "note": "info"}
        v = aliases.get(v, v)
        return cls(v)


_RANK = {Severity.INFO: 0, Severity.MINOR: 1, Severity.MAJOR: 2, Severity.CRITICAL: 3}


class Finding(BaseModel):
    """One review comment anchored to a line of the PR's new file version."""

    path: str
    line: int = Field(ge=1)
    severity: Severity = Severity.MINOR
    category: str = "general"
    message: str = Field(min_length=1, max_length=4000)
    suggestion: str | None = None
    source: str = "unknown"  # provider that produced it
    fingerprint: str | None = None  # stable id across pushes, set by the engine

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return Severity.parse(v) if isinstance(v, str) else v

    def key(self) -> tuple[str, int, str]:
        """Dedup key: same file, same line, same normalised message."""
        return (self.path, self.line, " ".join(self.message.lower().split()))


class PullRequestRef(BaseModel):
    """Everything the engine needs to know about the PR under review."""

    installation_id: int | None = None
    owner: str
    repo: str
    number: int
    head_sha: str
    base_sha: str | None = None
    title: str = ""
    body: str = ""
    author: str = ""
    draft: bool = False

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


class ReviewStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"


class ReviewResult(BaseModel):
    pr: PullRequestRef
    status: ReviewStatus
    findings: list[Finding] = []
    summary: str = ""
    files_reviewed: list[str] = []
    files_skipped: dict[str, str] = {}  # path -> reason
    dropped: int = 0  # findings discarded by validation
    provider: str = ""
    reason: str = ""  # why skipped/failed
    config_error: str = ""  # set when .ai-review.yml is invalid (shown on the PR)
    capped: bool = False  # findings were cut at max_comments
    # publishing options carried over from the repo config
    fail_on: Severity | None = Severity.CRITICAL
    suggestions: bool = True
