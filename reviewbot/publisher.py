"""Publishing a ReviewResult back to GitHub.

One review produces, on the PR:

* **inline comments**: one PR review (event ``COMMENT``) per 50 new findings,
  each comment anchored to its added line, with a ```` ```suggestion ```` block
  when a fix is known;
* a **sticky summary**: one issue comment, edited in place on every push;
* a **check run** on the head commit (``AI Code Review``) whose conclusion
  follows ``fail_on`` from ``.ai-review.yml``, with up to 50 annotations per
  request;
* when ``.ai-review.yml`` is invalid, a sticky **config error** comment and a
  failing check run instead; once the config is fixed the comment says so.

Re-pushes do not repeat comments: every inline comment carries a hidden
fingerprint (``<!-- reviewbot:fp=... -->``) derived from the flagged code, not
its line number. Findings whose fingerprint is already on the PR are skipped,
and earlier comments whose issue is gone are edited to say so.

Only comments written by a bot account (or by ``bot_login`` when configured)
are treated as ours, so a human pasting a marker cannot suppress findings.
"""
from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .github import GitHubError
from .models import Finding, ReviewResult, ReviewStatus, Severity

log = logging.getLogger(__name__)

CHECK_NAME = "AI Code Review"
MAX_COMMENTS_PER_REVIEW = 50  # keep each review request small and retryable
MAX_ANNOTATIONS = 50  # GitHub's per-request limit for check run annotations
MAX_CHECK_TEXT = 65_000  # GitHub caps output.summary/text at 65535 chars

FP_MARK = "<!-- reviewbot:fp={} -->"
FP_RE = re.compile(r"<!-- reviewbot:fp=([0-9a-f]{8,64}) -->")
RESOLVED_MARK = "<!-- reviewbot:resolved -->"
SUMMARY_MARK = "<!-- reviewbot:summary -->"
CONFIG_MARK = "<!-- reviewbot:config-error -->"
CONFIG_FIXED_MARK = "<!-- reviewbot:config-fixed -->"

ICON = {Severity.CRITICAL: "🔴", Severity.MAJOR: "🟠", Severity.MINOR: "🟡", Severity.INFO: "🔵"}
ANNOTATION_LEVEL = {Severity.CRITICAL: "failure", Severity.MAJOR: "warning",
                    Severity.MINOR: "notice", Severity.INFO: "notice"}
ORDER = (Severity.CRITICAL, Severity.MAJOR, Severity.MINOR, Severity.INFO)


# ---- rendering ---------------------------------------------------------------

def fence_for(text: str) -> str:
    """A backtick fence longer than any run inside ``text`` (so code with ``` survives)."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


_MARKER_RE = re.compile(r"<!--\s*reviewbot:", re.I)


def _defang(text: str) -> str:
    """Model output must not carry our hidden markers: a forged ``fp=`` marker
    would make the publisher match, keep or resolve the wrong thread."""
    return _MARKER_RE.sub("<!-- (removed) ", text)


def render_comment(f: Finding, *, suggestions: bool = True) -> str:
    parts = [f"{ICON[f.severity]} **{f.severity.value.title()}** · {_defang(f.category)}", "",
             _defang(f.message.strip())]
    if suggestions and f.suggestion is not None:
        code = _defang(f.suggestion.rstrip("\n"))
        fence = fence_for(code)
        parts += ["", f"{fence}suggestion", code, fence]
    if f.fingerprint:
        parts += ["", FP_MARK.format(f.fingerprint)]
    return "\n".join(parts)


def parse_fingerprint(body: str | None) -> str | None:
    m = FP_RE.search(body or "")
    return m.group(1) if m else None


def short(sha: str) -> str:
    return sha[:7]


def conclusion_for(result: ReviewResult) -> str:
    if result.config_error:
        return "failure"
    if result.status is ReviewStatus.SKIPPED:
        return "skipped"
    if result.status is ReviewStatus.FAILED:
        return "neutral"  # a bot outage must not block merges
    if result.fail_on is not None and any(f.severity.rank >= result.fail_on.rank for f in result.findings):
        return "failure"
    return "success"


def severity_counts(findings: list[Finding]) -> dict[str, int]:
    counts = {s.value: 0 for s in ORDER}
    for f in findings:
        counts[f.severity.value] += 1
    return counts


def check_title(result: ReviewResult) -> str:
    if result.config_error:
        return "Invalid .ai-review.yml"
    if result.status is ReviewStatus.SKIPPED:
        return f"Skipped: {result.reason}"
    if result.status is ReviewStatus.FAILED:
        return "Review could not complete"
    if not result.findings:
        return "No issues found"
    c = severity_counts(result.findings)
    return f"{len(result.findings)} finding(s): " + ", ".join(f"{n} {s}" for s, n in c.items() if n)


def annotation(f: Finding) -> dict[str, Any]:
    return {"path": f.path, "start_line": f.line, "end_line": f.line,
            "annotation_level": ANNOTATION_LEVEL[f.severity],
            "title": f"{f.severity.value}: {f.category}"[:255], "message": f.message[:64_000]}


def render_summary(result: ReviewResult, report: PublishReport) -> str:
    pr = result.pr
    lines = [SUMMARY_MARK, f"### 🤖 AI code review · `{short(pr.head_sha)}`", "",
             result.summary or check_title(result), ""]
    if result.findings:
        c = severity_counts(result.findings)
        lines += ["| Severity | Count |", "|---|---|"]
        lines += [f"| {ICON[s]} {s.value} | {c[s.value]} |" for s in ORDER if c[s.value]]
        lines.append("")
    stats = [f"**{report.posted}** new inline comment(s)"]
    if report.duplicates:
        stats.append(f"{report.duplicates} already on the PR")
    if report.resolved:
        stats.append(f"{report.resolved} earlier comment(s) resolved")
    lines += ["· ".join(stats) + ".", ""]
    if report.unanchored:
        lines += ["**Findings GitHub could not place inline:**", ""]
        lines += [f"- {ICON[f.severity]} `{f.path}:{f.line}` {f.message.strip()}" for f in report.unanchored]
        lines.append("")
    if result.files_skipped:
        lines += ["<details><summary>Skipped files</summary>", ""]
        lines += [f"- `{p}`: {why}" for p, why in sorted(result.files_skipped.items())]
        lines += ["", "</details>", ""]
    if result.reason:
        lines += [f"> ⚠️ {result.reason}", ""]
    lines.append(f"<sub>Provider: `{result.provider or 'n/a'}` · {len(result.files_reviewed)} file(s) reviewed"
                 f" · {result.dropped} finding(s) filtered</sub>")
    return "\n".join(lines)


def render_config_error(result: ReviewResult) -> str:
    err = result.config_error.strip()
    fence = fence_for(err)
    return "\n".join([
        CONFIG_MARK,
        f"### ⚠️ AI code review: invalid `.ai-review.yml` (`{short(result.pr.head_sha)}`)",
        "", "The review did not run because the repository config could not be read:", "",
        f"{fence}", err, fence, "",
        "Fix the file and push again. Every key is optional; unknown keys are rejected so typos do not "
        "silently fall back to defaults.",
    ])


# ---- publishing --------------------------------------------------------------

@dataclass
class PublishReport:
    check_run_id: int | None = None
    conclusion: str = ""
    review_ids: list[int] = field(default_factory=list)
    posted: int = 0
    duplicates: int = 0
    resolved: int = 0
    unanchored: list[Finding] = field(default_factory=list)
    summary_comment_id: int | None = None
    config_comment_id: int | None = None
    superseded: bool = False
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["unanchored"] = [f.model_dump(mode="json") for f in self.unanchored]
        return d


class ReviewPublisher:
    def __init__(self, gh: Any, *, check_name: str = CHECK_NAME, bot_login: str | None = None,
                 details_url: str | None = None):
        self.gh = gh
        self.check_name = check_name
        self.bot_login = bot_login
        self.details_url = details_url

    # -- identity --
    def _ours(self, comment: dict[str, Any]) -> bool:
        user = comment.get("user") or {}
        if self.bot_login:
            return user.get("login") == self.bot_login
        return user.get("type") == "Bot"

    # -- check run --
    async def start(self, pr) -> int | None:
        """Mark the head commit 'in progress'. Never raises: a missing
        ``checks:write`` permission must not stop the review itself."""
        payload: dict[str, Any] = {"name": self.check_name, "head_sha": pr.head_sha, "status": "in_progress",
                                   "output": {"title": "Reviewing…", "summary": "Review in progress."}}
        if self.details_url:
            payload["details_url"] = self.details_url
        try:
            run = await self.gh.create_check_run(pr.owner, pr.repo, payload, installation_id=pr.installation_id)
            return run.get("id")
        except GitHubError as e:
            log.warning("could not create check run on %s: %s", pr.full_name, e)
            return None

    async def _finish_check(self, result: ReviewResult, check_run_id: int | None,
                            report: PublishReport, text: str) -> None:
        pr = result.pr
        anns = [annotation(f) for f in result.findings]
        chunks = [anns[i:i + MAX_ANNOTATIONS] for i in range(0, len(anns), MAX_ANNOTATIONS)] or [[]]
        title = check_title(result)
        summary = (result.summary or result.reason or title)[:MAX_CHECK_TEXT]
        first = {"status": "completed", "conclusion": report.conclusion,
                 "output": {"title": title, "summary": summary, "text": text[:MAX_CHECK_TEXT],
                            "annotations": chunks[0]}}
        try:
            if check_run_id is None:
                run = await self.gh.create_check_run(
                    pr.owner, pr.repo, {"name": self.check_name, "head_sha": pr.head_sha, **first},
                    installation_id=pr.installation_id)
                check_run_id = run.get("id")
            else:
                await self.gh.update_check_run(pr.owner, pr.repo, check_run_id, first,
                                               installation_id=pr.installation_id)
            # GitHub appends annotations on each update; send the rest in batches.
            for chunk in chunks[1:]:
                await self.gh.update_check_run(
                    pr.owner, pr.repo, check_run_id,
                    {"output": {"title": title, "summary": summary, "annotations": chunk}},
                    installation_id=pr.installation_id)
        except GitHubError as e:
            log.warning("could not complete check run on %s: %s", pr.full_name, e)
            report.errors.append(f"check run: {e}")
        report.check_run_id = check_run_id

    # -- sticky issue comments --
    async def _upsert(self, result: ReviewResult, existing: dict[str, Any] | None, body: str) -> int | None:
        pr = result.pr
        if existing is not None:
            if existing.get("body") == body:
                return existing["id"]
            c = await self.gh.update_issue_comment(pr.owner, pr.repo, existing["id"], body,
                                                   installation_id=pr.installation_id)
        else:
            c = await self.gh.create_issue_comment(pr.owner, pr.repo, pr.number, body,
                                                   installation_id=pr.installation_id)
        return c.get("id")

    # -- inline review --
    async def _post_chunk(self, result: ReviewResult, chunk: list[Finding], body: str,
                          report: PublishReport) -> None:
        """Post one review; on HTTP 422 (a line GitHub cannot resolve, e.g. the
        PR moved on) split the chunk in halves until the bad comment is isolated,
        then list it in the summary instead of losing the whole review."""
        pr = result.pr
        comments = [{"path": f.path, "line": f.line, "side": "RIGHT",
                     "body": render_comment(f, suggestions=result.suggestions)} for f in chunk]
        try:
            review = await self.gh.create_review(pr.owner, pr.repo, pr.number, commit_id=pr.head_sha,
                                                 body=body, comments=comments,
                                                 installation_id=pr.installation_id)
        except GitHubError as e:
            if e.status != 422:
                raise
            if len(chunk) == 1:
                report.unanchored.append(chunk[0])
                return
            mid = len(chunk) // 2
            await self._post_chunk(result, chunk[:mid], body, report)
            await self._post_chunk(result, chunk[mid:], body, report)
            return
        report.posted += len(chunk)
        if review.get("id") is not None:
            report.review_ids.append(review["id"])

    async def publish(self, result: ReviewResult, check_run_id: int | None = None, *,
                      superseded: bool = False) -> PublishReport:
        """Publish ``result``. ``superseded`` means a newer commit of the same PR
        is already being reviewed: only this commit's check run is completed, so
        the PR conversation never goes backwards."""
        pr = result.pr
        report = PublishReport(check_run_id=check_run_id, conclusion=conclusion_for(result),
                               superseded=superseded)
        if superseded:
            await self._finish_check(result, check_run_id, report, "Superseded by a newer commit.")
            return report

        issue_comments = [c for c in await self.gh.list_issue_comments(
            pr.owner, pr.repo, pr.number, installation_id=pr.installation_id) if self._ours(c)]
        config_c = next((c for c in issue_comments if CONFIG_MARK in (c.get("body") or "")), None)
        summary_c = next((c for c in issue_comments if SUMMARY_MARK in (c.get("body") or "")), None)

        if result.config_error:
            report.config_comment_id = await self._upsert(result, config_c, render_config_error(result))
            await self._finish_check(result, check_run_id, report, render_config_error(result))
            return report

        if config_c is not None and CONFIG_FIXED_MARK not in (config_c.get("body") or ""):
            fixed = (f"{CONFIG_FIXED_MARK}\n✅ **Fixed** in `{short(pr.head_sha)}`. "
                     "The config is valid again.\n\n<details><summary>Previous error</summary>\n\n"
                     + (config_c.get("body") or "") + "\n\n</details>")
            report.config_comment_id = await self._upsert(result, config_c, fixed)

        if result.status is not ReviewStatus.DONE:
            await self._finish_check(result, check_run_id, report, result.reason)
            return report

        # Inline comments: skip what is already on the PR, mark what went away.
        existing = [c for c in await self.gh.list_review_comments(
            pr.owner, pr.repo, pr.number, installation_id=pr.installation_id)
            if self._ours(c) and not c.get("in_reply_to_id") and parse_fingerprint(c.get("body"))]
        open_fps = {parse_fingerprint(c["body"]) for c in existing if RESOLVED_MARK not in c["body"]}
        new = [f for f in result.findings if f.fingerprint not in open_fps]
        report.duplicates = len(result.findings) - len(new)

        for i in range(0, len(new), MAX_COMMENTS_PER_REVIEW):
            chunk = new[i:i + MAX_COMMENTS_PER_REVIEW]
            part = (f" (part {i // MAX_COMMENTS_PER_REVIEW + 1})" if len(new) > MAX_COMMENTS_PER_REVIEW else "")
            body = (f"🤖 AI review of `{short(pr.head_sha)}`{part}: {len(chunk)} new comment(s). "
                    "See the summary comment for the full picture.")
            await self._post_chunk(result, chunk, body, report)

        await self._mark_resolved(result, existing, report)
        report.summary_comment_id = await self._upsert(result, summary_c, render_summary(result, report))
        await self._finish_check(result, check_run_id, report, render_summary(result, report))
        return report

    async def _mark_resolved(self, result: ReviewResult, existing: list[dict[str, Any]],
                             report: PublishReport) -> None:
        """Edit our earlier comments whose finding is gone. Conservative: never
        when the finding list was capped, and never for a file that was not
        reviewed this time (skipped as too large, excluded, ...) unless it was deleted."""
        if result.capped:
            return
        pr = result.pr
        current = {f.fingerprint for f in result.findings}
        reviewed = set(result.files_reviewed)
        for c in existing:
            body = c["body"]
            if RESOLVED_MARK in body or parse_fingerprint(body) in current:
                continue
            path = c.get("path")
            skipped_why = result.files_skipped.get(path)
            if path not in reviewed and skipped_why is not None and skipped_why != "removed":
                continue
            new_body = (body + f"\n\n---\n✅ No longer flagged as of `{short(pr.head_sha)}`.\n"
                        + RESOLVED_MARK)
            try:
                await self.gh.update_review_comment(pr.owner, pr.repo, c["id"], new_body,
                                                    installation_id=pr.installation_id)
                report.resolved += 1
            except GitHubError as e:
                report.errors.append(f"resolve comment {c['id']}: {e}")
