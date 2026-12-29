import copy

import pytest

from reviewbot.diff import parse_patch
from reviewbot.engine import ReviewEngine, assign_fingerprints
from reviewbot.github import GitHubClient, GitHubError
from reviewbot.llm import ProviderError, default_registry
from reviewbot.models import Finding, PullRequestRef, ReviewResult, ReviewStatus, Severity
from reviewbot.publisher import (
    CONFIG_FIXED_MARK,
    CONFIG_MARK,
    RESOLVED_MARK,
    SUMMARY_MARK,
    ReviewPublisher,
    annotation,
    conclusion_for,
    fence_for,
    parse_fingerprint,
    render_comment,
)
from tests.conftest import load_json
from tests.fake_github import BOT, HUMAN, FakeGitHub

PR = PullRequestRef(owner="octo", repo="demo", number=7, head_sha="abc1234567", installation_id=1)


def pr(sha):
    return PR.model_copy(update={"head_sha": sha})


class Harness:
    """Engine + publisher wired to one FakeGitHub, like production."""

    def __init__(self, files=None, configs=None, registry=None, **pub_kw):
        self.fake = FakeGitHub(files if files is not None else load_json("pr_files.json"), configs)
        self.gh = GitHubClient(token="t", transport=self.fake.transport)
        self.engine = ReviewEngine(self.gh, registry or default_registry())
        self.pub = ReviewPublisher(self.gh, **pub_kw)

    async def run(self, sha="abc1234567", superseded=False):
        p = pr(sha)
        cid = await self.pub.start(p)
        result = await self.engine.review(p)
        report = await self.pub.publish(result, cid, superseded=superseded)
        return result, report

    def bot_inline(self):
        return [c for c in self.fake.review_comments if c["user"] == BOT]


@pytest.fixture
async def h():
    hx = Harness()
    yield hx
    await hx.gh.aclose()


def F(**kw):
    base = {"path": "a.py", "line": 3, "severity": "major", "category": "security",
            "message": "bad thing", "fingerprint": "0123456789abcdef"}
    return Finding(**{**base, **kw})


# ---- rendering ---------------------------------------------------------------

def test_render_comment_with_suggestion_and_fingerprint():
    body = render_comment(F(suggestion="    except Exception:"))
    assert body.startswith("🟠 **Major** · security\n\nbad thing")
    assert "```suggestion\n    except Exception:\n```" in body
    assert body.rstrip().endswith("<!-- reviewbot:fp=0123456789abcdef -->")
    assert parse_fingerprint(body) == "0123456789abcdef"


def test_suggestion_fence_outgrows_backticks_in_code():
    code = 'doc = """```py\\nx\\n```"""'
    assert fence_for(code) == "````"
    assert "````suggestion\n" in render_comment(F(suggestion=code))


def test_suggestions_can_be_turned_off_and_empty_suggestion_deletes_line():
    assert "suggestion" not in render_comment(F(suggestion="x = 1"), suggestions=False)
    assert "```suggestion\n\n```" in render_comment(F(suggestion=""))  # empty = delete the line


def test_parse_fingerprint_absent():
    assert parse_fingerprint("plain comment") is None and parse_fingerprint(None) is None


def R(status=ReviewStatus.DONE, findings=(), **kw):
    return ReviewResult(pr=PR, status=status, findings=list(findings), **kw)


@pytest.mark.parametrize("result,expected", [
    (R(ReviewStatus.FAILED, config_error="bad"), "failure"),
    (R(ReviewStatus.SKIPPED, reason="draft"), "skipped"),
    (R(ReviewStatus.FAILED, reason="provider down"), "neutral"),
    (R(findings=[F(severity="critical")]), "failure"),
    (R(findings=[F(severity="major")]), "success"),
    (R(findings=[F(severity="major")], fail_on=Severity.MAJOR), "failure"),
    (R(findings=[F(severity="critical")], fail_on=None), "success"),
    (R(), "success"),
])
def test_conclusion(result, expected):
    assert conclusion_for(result) == expected


def test_annotation_levels():
    assert annotation(F(severity="critical"))["annotation_level"] == "failure"
    assert annotation(F(severity="major"))["annotation_level"] == "warning"
    a = annotation(F(severity="info"))
    assert a["annotation_level"] == "notice" and a["start_line"] == a["end_line"] == 3


# ---- fingerprints -------------------------------------------------------------

def test_fingerprint_survives_line_shift_and_line_refs():
    before = parse_patch("@@ -0,0 +1,2 @@\n+x = 1\n+eval(data)", "m.py")
    after = parse_patch("@@ -0,0 +1,4 @@\n+import os\n+\n+x = 1\n+eval(data)", "m.py")
    f1 = assign_fingerprints([F(path="m.py", line=2, message="eval on line 2")], [before])[0]
    f2 = assign_fingerprints([F(path="m.py", line=4, message="eval on line 4")], [after])[0]
    assert f1.fingerprint == f2.fingerprint and len(f1.fingerprint) == 16


def test_fingerprint_changes_with_code_and_separates_identical_lines():
    fd = parse_patch("@@ -0,0 +1,3 @@\n+except:\n+pass\n+except:", "m.py")
    other = parse_patch("@@ -0,0 +1,1 @@\n+except ValueError:", "m.py")
    a, b = assign_fingerprints([F(path="m.py", line=1), F(path="m.py", line=3)], [fd])
    c = assign_fingerprints([F(path="m.py", line=1)], [other])[0]
    assert a.fingerprint != b.fingerprint and c.fingerprint not in (a.fingerprint, b.fingerprint)


async def test_engine_assigns_fingerprints_and_heuristic_suggestion(fake_source):
    r = await ReviewEngine(fake_source, default_registry()).review(PR)
    assert all(f.fingerprint for f in r.findings)
    bare = next(f for f in r.findings if "bare-except" in f.message)
    assert (bare.path, bare.line, bare.suggestion) == ("app/util.py", 4, "    except Exception:")


# ---- first review ---------------------------------------------------------------

async def test_first_push_posts_review_summary_and_check(h):
    _result, rep = await h.run()
    assert rep.posted == 4 and rep.duplicates == 0 and len(rep.review_ids) == 1
    review = h.fake.reviews[0]
    assert review["event"] == "COMMENT" and review["commit_id"] == "abc1234567"
    assert {(c["path"], c["line"], c["side"]) for c in review["comments"]} == {
        ("app/db.py", 25, "RIGHT"), ("app/db.py", 5, "RIGHT"),
        ("app/util.py", 1, "RIGHT"), ("app/util.py", 4, "RIGHT")}
    util4 = next(c for c in review["comments"] if c["line"] == 4)
    assert "```suggestion\n    except Exception:\n```" in util4["body"]
    assert all(parse_fingerprint(c["body"]) for c in review["comments"])
    # sticky summary
    [summary] = h.fake.issue_comments
    assert SUMMARY_MARK in summary["body"] and "`abc1234`" in summary["body"]
    assert "| 🔴 critical | 1 |" in summary["body"] and "`package-lock.json`" in summary["body"]
    # check run: in progress first, then completed with annotations
    [run] = h.fake.check_runs.values()
    assert run["name"] == "AI Code Review" and run["head_sha"] == "abc1234567"
    assert run["status"] == "completed" and run["conclusion"] == "failure"  # a critical finding
    assert len(run["annotations"]) == 4 and rep.check_run_id == run["id"]
    assert run["output"]["title"].startswith("4 finding(s): 1 critical, 1 major, 2 minor")


async def test_clean_pr_gets_success_and_no_review():
    files = [{"filename": "ok.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+x = 1"}]
    hx = Harness(files=files)
    _, rep = await hx.run()
    assert rep.posted == 0 and hx.fake.reviews == [] and rep.conclusion == "success"
    assert "No issues found" in hx.fake.issue_comments[0]["body"]
    await hx.gh.aclose()


# ---- re-pushes ------------------------------------------------------------------

async def test_repush_same_code_posts_nothing_new(h):
    await h.run("sha1aaaaaaa")
    _, rep = await h.run("sha2bbbbbbb")
    assert rep.posted == 0 and rep.duplicates == 4 and len(h.fake.reviews) == 1
    assert len(h.bot_inline()) == 4
    [summary] = h.fake.issue_comments  # edited in place, not duplicated
    assert "`sha2bbb`" in summary["body"] and "4 already on the PR" in summary["body"]
    assert len(h.fake.check_runs) == 2  # one check run per commit
    assert h.fake.count("PATCH", r"/issues/comments/") == 1


async def test_identical_summary_is_not_rewritten():
    files = [{"filename": "ok.py", "status": "added", "patch": "@@ -0,0 +1 @@\n+x = 1"}]
    hx = Harness(files=files)
    result = await hx.engine.review(PR)
    await hx.pub.publish(result)
    await hx.pub.publish(result)  # e.g. a re-run of the same commit
    assert len(hx.fake.issue_comments) == 1 and hx.fake.count("PATCH", r"/issues/comments/") == 0
    await hx.gh.aclose()


def shifted_files():
    files = copy.deepcopy(load_json("pr_files.json"))
    util = files[1]
    util["patch"] = util["patch"].replace("@@ -0,0 +1,6 @@\n", "@@ -0,0 +1,8 @@\n+import os\n+\n")
    return files


async def test_line_shift_does_not_duplicate_comments(h):
    await h.run("sha1aaaaaaa")
    h.fake.files = shifted_files()
    result, rep = await h.run("sha2bbbbbbb")
    assert {(f.path, f.line) for f in result.findings if f.path == "app/util.py"} == {
        ("app/util.py", 3), ("app/util.py", 6)}
    assert rep.posted == 0 and rep.duplicates == 4 and rep.resolved == 0


async def test_fixed_issue_marks_comment_resolved(h):
    await h.run("sha1aaaaaaa")
    files = copy.deepcopy(load_json("pr_files.json"))
    files[0]["patch"] = files[0]["patch"].replace('\n+API_KEY = "sk-live-abcdef1234567890"', "\n+API_KEY = None")
    h.fake.files = files
    _, rep = await h.run("sha2bbbbbbb")
    assert rep.resolved == 1 and rep.posted == 0
    [secret] = [c for c in h.bot_inline() if c["line"] == 25]
    assert RESOLVED_MARK in secret["body"] and "No longer flagged as of `sha2bbb`" in secret["body"]
    # a third push does not edit it again
    assert "1 earlier comment(s) resolved" in h.fake.issue_comments[0]["body"]
    _, rep3 = await h.run("sha3ccccccc")
    assert rep3.resolved == 0 and secret["body"].count(RESOLVED_MARK) == 1


async def test_reintroduced_issue_is_posted_again(h):
    await h.run("sha1aaaaaaa")
    original = h.fake.files
    h.fake.files = [f for f in original if f["filename"] != "app/db.py"]
    _, rep = await h.run("sha2bbbbbbb")  # db.py left the PR -> its 2 comments resolved
    assert rep.resolved == 2
    h.fake.files = original
    _, rep = await h.run("sha3ccccccc")
    assert rep.posted == 2 and rep.duplicates == 2


async def test_skipped_file_is_not_marked_resolved():
    hx = Harness()
    await hx.run("sha1aaaaaaa")
    hx.fake.configs[".ai-review.yml"] = "max_changed_lines: 3"  # db.py (4 changed) now skipped as too large
    result, rep = await hx.run("sha2bbbbbbb")
    assert result.files_skipped["app/db.py"].startswith("too large") and rep.resolved == 0
    await hx.gh.aclose()


async def test_capped_review_never_resolves():
    hx = Harness()
    await hx.run("sha1aaaaaaa")
    hx.fake.configs[".ai-review.yml"] = "max_comments: 1"
    result, rep = await hx.run("sha2bbbbbbb")
    assert result.capped and rep.resolved == 0 and rep.duplicates == 1
    await hx.gh.aclose()


async def test_human_comment_with_marker_is_not_ours(h):
    result = await h.engine.review(PR)
    fp = result.findings[0].fingerprint
    h.fake.add_review_comment(f"spoof <!-- reviewbot:fp={fp} -->", user=HUMAN)
    rep = await h.pub.publish(result)
    assert rep.posted == 4 and rep.duplicates == 0
    assert all("spoof" in c["body"] for c in h.fake.review_comments if c["user"] == HUMAN)


async def test_bot_login_restricts_ownership():
    hx = Harness(bot_login="reviewbot[bot]")
    result = await hx.engine.review(PR)
    other_bot = {"login": "dependabot[bot]", "type": "Bot"}
    hx.fake.add_review_comment(f"x <!-- reviewbot:fp={result.findings[0].fingerprint} -->", user=other_bot)
    rep = await hx.pub.publish(result)
    assert rep.posted == 4
    await hx.gh.aclose()


async def test_replies_to_our_comments_are_ignored(h):
    result = await h.engine.review(PR)
    h.fake.add_review_comment(f"reply <!-- reviewbot:fp={result.findings[0].fingerprint} -->",
                              in_reply_to_id=1)
    rep = await h.pub.publish(result)
    assert rep.posted == 4


# ---- robustness -----------------------------------------------------------------

async def test_unresolvable_line_falls_back_to_summary(h):
    h.fake.unresolvable = {("app/db.py", 25)}
    _, rep = await h.run()
    assert rep.posted == 3 and [(f.path, f.line) for f in rep.unanchored] == [("app/db.py", 25)]
    assert "could not place inline" in h.fake.issue_comments[0]["body"]
    assert "`app/db.py:25`" in h.fake.issue_comments[0]["body"]
    assert h.fake.count("POST", r"/pulls/7/reviews$") <= 5  # bisection, not one call per comment


def many_files(n):
    patch = f"@@ -0,0 +1,{n} @@\n" + "\n".join("+try:\n+    x()\n+except:" for _ in range(n // 3))
    return [{"filename": "big.py", "status": "added", "patch": patch}]


async def test_large_review_is_chunked_and_annotations_batched():
    hx = Harness(files=many_files(360), configs={".ai-review.yml": "max_comments: 200\nmax_changed_lines: 2000"})
    result, rep = await hx.run()
    assert len(result.findings) == 120 and rep.posted == 120
    assert [len(r["comments"]) for r in hx.fake.reviews] == [50, 50, 20]
    assert "(part 3)" in hx.fake.reviews[2]["body"]
    [run] = hx.fake.check_runs.values()
    assert len(run["annotations"]) == 120
    assert hx.fake.count("PATCH", r"/check-runs/") == 3  # complete + 2 annotation batches
    await hx.gh.aclose()


async def test_missing_checks_permission_does_not_block_review(h):
    h.fake.checks_forbidden = True
    _, rep = await h.run()
    assert rep.check_run_id is None and rep.posted == 4
    assert rep.errors and rep.errors[0].startswith("check run")


async def test_server_error_on_review_propagates(h):
    h.fake.review_status = 502
    with pytest.raises(GitHubError):
        await h.run()


async def test_superseded_only_completes_check(h):
    _, rep = await h.run(superseded=True)
    assert rep.superseded and h.fake.reviews == [] and h.fake.issue_comments == []
    [run] = h.fake.check_runs.values()
    assert run["status"] == "completed"


# ---- config errors and other outcomes -----------------------------------------

async def test_config_error_shown_on_pr_then_marked_fixed():
    hx = Harness(configs={".ai-review.yml": "max_files: -1\nsurprise: 1"})
    result, rep = await hx.run("sha1aaaaaaa")
    assert result.config_error and rep.conclusion == "failure" and hx.fake.reviews == []
    [c] = hx.fake.issue_comments
    assert CONFIG_MARK in c["body"] and "max_files" in c["body"] and "surprise" in c["body"]
    [run] = hx.fake.check_runs.values()
    assert run["conclusion"] == "failure" and run["output"]["title"] == "Invalid .ai-review.yml"

    await hx.run("sha2bbbbbbb")  # still broken: same comment updated, not a second one
    assert len(hx.fake.issue_comments) == 1 and "`sha2bbb`" in hx.fake.issue_comments[0]["body"]

    hx.fake.configs[".ai-review.yml"] = "min_severity: minor"
    _, rep = await hx.run("sha3ccccccc")
    cfg_c, summary = hx.fake.issue_comments
    assert CONFIG_FIXED_MARK in cfg_c["body"] and "Fixed** in `sha3ccc`" in cfg_c["body"]
    assert SUMMARY_MARK in summary["body"] and rep.posted == 4
    patches = hx.fake.count("PATCH", r"/issues/comments/")
    await hx.run("sha4ddddddd")
    # the fixed note is written once; later pushes only touch the summary
    assert hx.fake.count("PATCH", r"/issues/comments/") - patches == 1
    await hx.gh.aclose()


async def test_invalid_yaml_syntax_is_reported():
    hx = Harness(configs={".ai-review.yml": "include: [unclosed"})
    result, _ = await hx.run()
    assert "invalid YAML" in result.config_error
    assert "invalid YAML" in hx.fake.issue_comments[0]["body"]
    await hx.gh.aclose()


async def test_disabled_repo_check_skipped_without_comments():
    hx = Harness(configs={".ai-review.yml": "enabled: false"})
    _, rep = await hx.run()
    assert rep.conclusion == "skipped" and hx.fake.issue_comments == [] and hx.fake.reviews == []
    assert next(iter(hx.fake.check_runs.values()))["output"]["title"] == "Skipped: disabled in config"
    await hx.gh.aclose()


class Down:
    name = "down"

    async def review(self, request):
        raise ProviderError("503 from model")


async def test_provider_outage_is_neutral_not_failure():
    reg = default_registry()
    reg.register("down", Down)
    hx = Harness(configs={".ai-review.yml": "provider: down"}, registry=reg)
    _, rep = await hx.run()
    run = next(iter(hx.fake.check_runs.values()))
    assert rep.conclusion == "neutral" and run["output"]["title"] == "Review could not complete"
    assert hx.fake.reviews == []
    await hx.gh.aclose()


async def test_fail_on_and_suggestions_from_config():
    hx = Harness(configs={".ai-review.yml": "fail_on: none\nsuggestions: false"})
    result, rep = await hx.run()
    assert rep.conclusion == "success" and result.fail_on is None
    assert all("```suggestion" not in c["comments"][0]["body"] for c in hx.fake.reviews)
    assert all(f.suggestion is None for f in result.findings)
    await hx.gh.aclose()


async def test_list_review_comments_paginates():
    fake = FakeGitHub([])
    for i in range(130):
        fake.add_review_comment(f"c{i}")
    gh = GitHubClient(token="t", transport=fake.transport)
    assert len(await gh.list_review_comments("o", "r", 7)) == 130
    assert fake.count("GET", r"/pulls/7/comments") == 2
    await gh.aclose()


def test_render_summary_lists_skipped_files_and_reason():
    from reviewbot.publisher import PublishReport, render_summary

    res = ReviewResult(pr=PullRequestRef(owner="o", repo="r", number=1, head_sha="abcdef1234"),
                       status=ReviewStatus.DONE, files_reviewed=["a.py"],
                       files_skipped={"z.bin": "binary", "b.lock": "generated"},
                       reason="provider degraded")
    out = render_summary(res, PublishReport())
    assert "<summary>Skipped files</summary>" in out
    assert out.index("`b.lock`") < out.index("`z.bin`")          # sorted, deterministic
    assert "> ⚠️ provider degraded" in out
    assert "Provider: `n/a` · 1 file(s) reviewed" in out
