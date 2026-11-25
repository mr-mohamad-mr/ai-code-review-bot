import pytest

from reviewbot.config import RepoConfig
from reviewbot.diff import parse_patch
from reviewbot.engine import ReviewEngine
from reviewbot.llm import ProviderError, default_registry
from reviewbot.models import Finding, PullRequestRef, ReviewStatus, Severity
from tests.conftest import FakeSource

PR = PullRequestRef(owner="octo", repo="demo", number=7, head_sha="abc123", installation_id=1)


def engine(source, **kw):
    return ReviewEngine(source, default_registry(), **kw)


async def test_end_to_end_default_config(fake_source):
    r = await engine(fake_source).review(PR)
    assert r.status is ReviewStatus.DONE and r.provider == "heuristic"
    got = [(f.path, f.line, f.severity.value) for f in r.findings]
    assert got == [("app/db.py", 25, "critical"), ("app/db.py", 5, "major"),
                   ("app/util.py", 1, "minor"), ("app/util.py", 4, "minor")]
    assert r.files_reviewed == ["app/db.py", "app/util.py"]
    assert set(r.files_skipped) == {"package-lock.json", "old.py", "logo.png"}
    assert r.dropped == 2  # the two info findings under the minor floor
    assert r.summary.startswith("4 finding(s) in 2 file(s): 1 critical, 1 major, 2 minor.")
    # config looked up at the head commit
    assert ("get_file", ".ai-review.yml", "abc123") in fake_source.calls


async def test_info_floor_keeps_everything():
    src = FakeSource(configs={".ai-review.yml": "min_severity: info"})
    r = await engine(src).review(PR)
    assert len(r.findings) == 6 and r.dropped == 0


async def test_config_from_github_dir_and_disabled_rule():
    src = FakeSource(configs={".github/ai-review.yml": "min_severity: info\nrules: {disable: [todo-comment]}"})
    r = await engine(src).review(PR)
    assert all("todo-comment" not in f.message for f in r.findings) and len(r.findings) == 5


async def test_disabled_repo_skipped():
    r = await engine(FakeSource(configs={".ai-review.yml": "enabled: false"})).review(PR)
    assert r.status is ReviewStatus.SKIPPED and r.reason == "disabled in config"


async def test_draft_skipped_unless_opted_in():
    draft = PR.model_copy(update={"draft": True})
    assert (await engine(FakeSource()).review(draft)).status is ReviewStatus.SKIPPED
    src = FakeSource(configs={".ai-review.yml": "review_drafts: true"})
    assert (await engine(src).review(draft)).status is ReviewStatus.DONE


async def test_invalid_config_fails_with_reason():
    r = await engine(FakeSource(configs={".ai-review.yml": "max_files: -1"})).review(PR)
    assert r.status is ReviewStatus.FAILED and "invalid .ai-review.yml" in r.reason


async def test_unknown_provider_fails():
    r = await engine(FakeSource(configs={".ai-review.yml": "provider: gemini"})).review(PR)
    assert r.status is ReviewStatus.FAILED and "unknown provider" in r.reason


async def test_no_reviewable_files():
    src = FakeSource(files=[{"filename": "yarn.lock", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"}])
    r = await engine(src).review(PR)
    assert r.status is ReviewStatus.SKIPPED and r.files_skipped == {"yarn.lock": "excluded by **/*.lock"}


async def test_max_comments_cap():
    src = FakeSource(configs={".ai-review.yml": "min_severity: info\nmax_comments: 2"})
    r = await engine(src).review(PR)
    assert [f.severity for f in r.findings] == [Severity.CRITICAL, Severity.MAJOR]
    assert r.dropped == 4


def big(n):
    return "@@ -0,0 +1,%d @@\n" % n + "\n".join(f"+x{i} = {i}" for i in range(n))


def test_select_files_limits():
    e = engine(FakeSource())
    files = [parse_patch(big(10), f"f{i}.py") for i in range(4)] + [parse_patch(big(50), "huge.py")]
    sel, skipped = e.select_files(files, RepoConfig(max_files=2, max_changed_lines=20))
    assert [f.path for f in sel] == ["f0.py", "f1.py"]
    assert skipped["f2.py"].startswith("over max_files") and skipped["huge.py"].startswith("too large")


def test_batches_respect_budget():
    e = engine(FakeSource(), batch_line_budget=25)
    files = [parse_patch(big(10), f"f{i}.py") for i in range(5)] + [parse_patch(big(100), "big.py")]
    sizes = [[f.path for f in b] for b in e.batches(files)]
    assert sizes == [["f0.py", "f1.py"], ["f2.py", "f3.py"], ["f4.py"], ["big.py"]]


def test_validate_drops_hallucinated_lines_and_dupes():
    fd = parse_patch("@@ -1,2 +1,3 @@\n a\n+b\n c", "m.py")
    mk = lambda **kw: Finding(**{"path": "m.py", "line": 2, "message": "bad", "severity": "major", **kw})
    found = [mk(), mk(message="  BAD "),            # duplicate after normalising
             mk(line=1),                            # context line, not added
             mk(line=99),                           # not in diff
             mk(path="other.py"),                   # file not reviewed
             mk(path="./m.py", message="other")]   # ./ prefix normalised
    kept, dropped = ReviewEngine.validate(found, [fd], RepoConfig())
    assert [(f.path, f.line, f.message) for f in kept] == [("m.py", 2, "bad"), ("m.py", 2, "other")]
    assert dropped == 4


class FlakyProvider:
    name = "flaky"

    def __init__(self, fail_on):
        self.fail_on, self.calls = fail_on, 0

    async def review(self, request):
        self.calls += 1
        if self.calls in self.fail_on:
            raise ProviderError("rate limited")
        fd = request.files[0]
        return [Finding(path=fd.path, line=min(fd.added_lines), message="x", severity="major")]


async def test_partial_provider_failure_still_done():
    reg = default_registry()
    reg.register("flaky", lambda: FlakyProvider({1}))
    src = FakeSource(configs={".ai-review.yml": "provider: flaky"})
    r = await ReviewEngine(src, reg, batch_line_budget=1).review(PR)
    assert r.status is ReviewStatus.DONE and r.reason == "1 of 2 batches failed" and len(r.findings) == 1


async def test_total_provider_failure_is_failed():
    reg = default_registry()
    reg.register("flaky", lambda: FlakyProvider({1, 2}))
    src = FakeSource(configs={".ai-review.yml": "provider: flaky"})
    r = await ReviewEngine(src, reg, batch_line_budget=1).review(PR)
    assert r.status is ReviewStatus.FAILED and "rate limited" in r.reason
