"""Review engine: config -> file selection -> provider batches -> validated findings."""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Protocol

from .config import CONFIG_PATHS, ConfigError, RepoConfig, load_config
from .diff import FileDiff
from .llm import ProviderError, ProviderRegistry, ReviewRequest
from .models import Finding, PullRequestRef, ReviewResult, ReviewStatus

log = logging.getLogger(__name__)


class PRSource(Protocol):
    """Where PR data comes from (GitHub in production, fixtures in tests)."""

    async def get_file(self, owner: str, repo: str, path: str, ref: str,
                       installation_id: int | None = None) -> str | None: ...

    async def pr_file_diffs(self, owner: str, repo: str, number: int,
                            installation_id: int | None = None) -> list[FileDiff]: ...


class ReviewEngine:
    def __init__(self, source: PRSource, registry: ProviderRegistry, *,
                 batch_line_budget: int = 800):
        self.source = source
        self.registry = registry
        self.batch_line_budget = batch_line_budget

    async def load_repo_config(self, pr: PullRequestRef) -> RepoConfig:
        """Read ``.ai-review.yml`` from the PR's *base* commit.

        Reading it from the head would let the PR under review rewrite the rules
        it is judged by (``enabled: false``, ``min_severity: critical``, custom
        ``instructions`` telling the model to report nothing). A config change
        therefore takes effect once it is merged, like CODEOWNERS. The head is
        used only when the event carries no base SHA.
        """
        ref = pr.base_sha or pr.head_sha
        for path in CONFIG_PATHS:
            text = await self.source.get_file(pr.owner, pr.repo, path, ref, pr.installation_id)
            if text is not None:
                return load_config(text)
        return RepoConfig()

    def select_files(self, files: list[FileDiff], cfg: RepoConfig
                     ) -> tuple[list[FileDiff], dict[str, str]]:
        selected: list[FileDiff] = []
        skipped: dict[str, str] = {}
        for fd in files:
            if fd.status == "removed":
                skipped[fd.path] = "removed"
                continue
            if fd.binary:
                skipped[fd.path] = "binary or too large for GitHub to show a patch"
                continue
            ok, why = cfg.path_allowed(fd.path)
            if not ok:
                skipped[fd.path] = why
                continue
            if fd.additions == 0:
                skipped[fd.path] = "no added lines"
                continue
            if fd.changed_lines > cfg.max_changed_lines:
                skipped[fd.path] = f"too large ({fd.changed_lines} changed lines)"
                continue
            if len(selected) >= cfg.max_files:
                skipped[fd.path] = f"over max_files ({cfg.max_files})"
                continue
            selected.append(fd)
        return selected, skipped

    def batches(self, files: list[FileDiff]) -> list[list[FileDiff]]:
        """Greedy packing by changed-line budget; a big file gets its own batch."""
        out: list[list[FileDiff]] = []
        cur: list[FileDiff] = []
        size = 0
        for fd in files:
            n = max(fd.changed_lines, 1)
            if cur and size + n > self.batch_line_budget:
                out.append(cur)
                cur, size = [], 0
            cur.append(fd)
            size += n
        if cur:
            out.append(cur)
        return out

    @classmethod
    def validate(cls, findings: list[Finding], files: list[FileDiff], cfg: RepoConfig
                 ) -> tuple[list[Finding], int]:
        kept, dropped, _ = cls.validate_all(findings, files, cfg)
        return kept, dropped

    @staticmethod
    def validate_all(findings: list[Finding], files: list[FileDiff], cfg: RepoConfig
                     ) -> tuple[list[Finding], int, bool]:
        """Keep findings on added lines of reviewed files, above the severity floor,
        deduplicated, most severe first, capped at max_comments."""
        added = {fd.path: set(fd.added_lines) for fd in files}
        seen: set[tuple[str, int, str]] = set()
        kept: list[Finding] = []
        dropped = 0
        for f in findings:
            path = f.path.removeprefix("./").removeprefix("b/") if f.path not in added else f.path
            if path != f.path:
                f = f.model_copy(update={"path": path})
            if f.path not in added or f.line not in added[f.path]:
                dropped += 1
                continue
            if f.severity.rank < cfg.min_severity.rank:
                dropped += 1
                continue
            k = f.key()
            if k in seen:
                dropped += 1
                continue
            seen.add(k)
            kept.append(f)
        kept.sort(key=lambda f: (-f.severity.rank, f.path, f.line))
        capped = len(kept) > cfg.max_comments
        if capped:
            dropped += len(kept) - cfg.max_comments
            kept = kept[: cfg.max_comments]
        return kept, dropped, capped

    async def review(self, pr: PullRequestRef) -> ReviewResult:
        try:
            cfg = await self.load_repo_config(pr)
        except ConfigError as e:
            return ReviewResult(pr=pr, status=ReviewStatus.FAILED, reason=f"invalid .ai-review.yml: {e}",
                                config_error=str(e))
        if not cfg.enabled:
            return ReviewResult(pr=pr, status=ReviewStatus.SKIPPED, reason="disabled in config")
        if pr.draft and not cfg.review_drafts:
            return ReviewResult(pr=pr, status=ReviewStatus.SKIPPED, reason="draft pull request")
        try:
            provider = self.registry.get(cfg.provider)
        except KeyError as e:
            return ReviewResult(pr=pr, status=ReviewStatus.FAILED, reason=str(e.args[0]))

        files = await self.source.pr_file_diffs(pr.owner, pr.repo, pr.number, pr.installation_id)
        selected, skipped = self.select_files(files, cfg)
        if not selected:
            return ReviewResult(pr=pr, status=ReviewStatus.SKIPPED, provider=provider.name,
                                files_skipped=skipped, reason="no reviewable files")

        raw: list[Finding] = []
        errors: list[str] = []
        batches = self.batches(selected)
        for batch in batches:
            req = ReviewRequest(pr=pr, files=batch, instructions=cfg.instructions,
                                disabled_rules=cfg.rules.disable, model=cfg.model,
                                max_lines_per_file=cfg.max_changed_lines)
            try:
                raw.extend(await provider.review(req))
            except ProviderError as e:
                log.warning("provider %s failed on %s: %s", provider.name, pr.full_name, e)
                errors.append(str(e))
        if errors and len(errors) == len(batches):
            return ReviewResult(pr=pr, status=ReviewStatus.FAILED, provider=provider.name,
                                files_skipped=skipped, reason="provider failed: " + errors[0])

        findings, dropped, capped = self.validate_all(raw, selected, cfg)
        findings = assign_fingerprints(findings, selected)
        if not cfg.suggestions:
            findings = [f.model_copy(update={"suggestion": None}) for f in findings]
        result = ReviewResult(pr=pr, status=ReviewStatus.DONE, findings=findings, capped=capped,
                              fail_on=cfg.fail_on, suggestions=cfg.suggestions,
                              files_reviewed=[f.path for f in selected], files_skipped=skipped,
                              dropped=dropped, provider=provider.name,
                              reason=(f"{len(errors)} of {len(batches)} batches failed" if errors else ""))
        result.summary = summarize(result)
        return result


_LINE_REF = re.compile(r"\b(?:line|l\.?)\s*\d+\b", re.I)


def _norm(text: str) -> str:
    return " ".join(_LINE_REF.sub("", text).lower().split())


def assign_fingerprints(findings: list[Finding], files: list[FileDiff]) -> list[Finding]:
    """Give each finding an id that survives line shifts between pushes.

    It hashes the file, category, message (line references stripped) and the
    *content* of the flagged line, not its number, so the same issue on a line
    that moved after a rebase or an edit above it keeps its id. Identical
    issues on identical lines in one file are told apart by occurrence order.
    """
    text = {fd.path: fd.added_lines for fd in files}
    seen: dict[str, int] = {}
    fps: dict[int, str] = {}
    for i in sorted(range(len(findings)), key=lambda i: (findings[i].path, findings[i].line)):
        f = findings[i]
        code = " ".join(text.get(f.path, {}).get(f.line, "").split())
        base = "\x1f".join((f.path, f.category.lower(), _norm(f.message), code))
        n = seen.get(base, 0)
        seen[base] = n + 1
        fps[i] = hashlib.sha256(f"{base}\x1f{n}".encode()).hexdigest()[:16]
    return [f.model_copy(update={"fingerprint": fps[i]}) for i, f in enumerate(findings)]


def summarize(r: ReviewResult) -> str:
    if not r.findings:
        head = f"No issues found in {len(r.files_reviewed)} file(s)."
    else:
        counts: dict[str, int] = {}
        for f in r.findings:
            counts[f.severity.value] = counts.get(f.severity.value, 0) + 1
        order = ["critical", "major", "minor", "info"]
        parts = [f"{counts[s]} {s}" for s in order if s in counts]
        head = (f"{len(r.findings)} finding(s) in {len(r.files_reviewed)} file(s): "
                + ", ".join(parts) + ".")
    if r.files_skipped:
        head += f" Skipped {len(r.files_skipped)} file(s)."
    return head
