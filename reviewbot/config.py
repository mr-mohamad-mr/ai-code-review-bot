"""Per-repository configuration (``.ai-review.yml`` in the repo root).

Example::

    enabled: true
    provider: heuristic          # or "openai" (any OpenAI-compatible endpoint)
    model: gpt-4o-mini
    min_severity: minor          # info | minor | major | critical
    max_files: 25
    max_changed_lines: 1500      # per file; bigger files are skipped
    max_comments: 30
    review_drafts: false
    fail_on: critical            # check run fails at/above this severity; "none" never fails
    suggestions: true            # attach ```suggestion blocks when a fix is known
    include: ["**"]
    exclude: ["**/*.lock", "dist/**", "**/*.min.js"]
    instructions: |
      We use FastAPI; flag blocking I/O inside async handlers.
    rules:
      disable: [todo-comment]
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .models import Severity

CONFIG_PATHS = (".ai-review.yml", ".ai-review.yaml", ".github/ai-review.yml")

DEFAULT_EXCLUDE = [
    "**/*.lock", "**/package-lock.json", "**/yarn.lock", "**/pnpm-lock.yaml",
    "**/poetry.lock", "**/*.min.js", "**/*.min.css", "**/*.map",
    "dist/**", "build/**", "vendor/**", "node_modules/**", "**/__snapshots__/**",
    "**/*.png", "**/*.jpg", "**/*.jpeg", "**/*.gif", "**/*.svg", "**/*.ico", "**/*.pdf",
]


class ConfigError(ValueError):
    pass


class RulesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disable: list[str] = []


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    provider: str = "heuristic"
    model: str | None = None
    min_severity: Severity = Severity.MINOR
    max_files: int = Field(25, ge=1, le=300)
    max_changed_lines: int = Field(1500, ge=1, le=20000)
    max_comments: int = Field(30, ge=0, le=200)
    review_drafts: bool = False
    fail_on: Severity | None = Severity.CRITICAL
    suggestions: bool = True
    include: list[str] = ["**"]
    exclude: list[str] = []
    use_default_excludes: bool = True
    instructions: str = Field("", max_length=4000)
    rules: RulesConfig = RulesConfig()

    @field_validator("min_severity", mode="before")
    @classmethod
    def _sev(cls, v):
        return Severity.parse(v) if isinstance(v, str) else v

    @field_validator("fail_on", mode="before")
    @classmethod
    def _fail_on(cls, v):
        if v is None or (isinstance(v, str) and v.strip().lower() in ("none", "never", "off", "")):
            return None
        if v is False:
            return None
        return Severity.parse(v) if isinstance(v, str) else v

    @field_validator("provider")
    @classmethod
    def _prov(cls, v: str) -> str:
        v = v.strip().lower()
        if not re.fullmatch(r"[a-z0-9_\-]+", v):
            raise ValueError("provider must be a simple name")
        return v

    @property
    def all_excludes(self) -> list[str]:
        return (DEFAULT_EXCLUDE if self.use_default_excludes else []) + list(self.exclude)

    def path_allowed(self, path: str) -> tuple[bool, str]:
        """Return (allowed, reason)."""
        if not any(glob_match(p, path) for p in self.include):
            return False, "not included"
        for pat in self.all_excludes:
            if glob_match(pat, path):
                return False, f"excluded by {pat}"
        return True, ""


def load_config(text: str | None) -> RepoConfig:
    """Parse YAML text; ``None``/empty means defaults."""
    if text is None or not text.strip():
        return RepoConfig()
    try:
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"invalid YAML: {e}") from e
    if data is None:
        return RepoConfig()
    if not isinstance(data, dict):
        raise ConfigError("config must be a mapping")
    try:
        return RepoConfig.model_validate(data)
    except ValidationError as e:
        msgs = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
        raise ConfigError(msgs) from e


@lru_cache(maxsize=512)
def _glob_to_re(pattern: str) -> re.Pattern[str]:
    """Gitignore-flavoured glob: ``*`` within a segment, ``**`` across segments,
    ``?`` one char, ``[...]`` classes. A pattern without ``/`` matches the
    basename anywhere (like ``*.py``)."""
    pat = pattern.strip()
    anchored = "/" in pat.rstrip("/")
    if pat.endswith("/"):
        pat += "**"
    if pat.startswith("/"):
        pat = pat[1:]
    i, out = 0, []
    while i < len(pat):
        c = pat[i]
        if c == "*":
            if pat[i:i + 2] == "**":
                i += 2
                if i < len(pat) and pat[i] == "/":
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pat.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
            else:
                cls = pat[i + 1:j]
                if cls.startswith("!"):
                    cls = "^" + cls[1:]
                out.append(f"[{cls}]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    body = "".join(out)
    prefix = "" if anchored else "(?:.*/)?"
    return re.compile(f"^{prefix}{body}$")


def glob_match(pattern: str, path: str) -> bool:
    return bool(_glob_to_re(pattern).match(path.lstrip("/")))
