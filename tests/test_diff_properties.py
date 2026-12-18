"""Property-based tests for the diff parser (Hypothesis).

Strategy: generate an old file and a sequence of edits, write the unified-diff
hunk a correct tool would emit, parse it, and check rules that must hold for
every input rather than a handful of examples:

* roundtrip: old and new file content are rebuilt exactly from the parsed lines;
* line numbers are consecutive and start where the hunk header says;
* the commentable set is exactly the new-file range of the hunk;
* a hunk that is cut short or runs long is rejected, never silently accepted;
* parsing a whole ``git diff`` block gives the same result as the per-file patch.
"""
from hypothesis import given, settings
from hypothesis import strategies as st

from reviewbot.diff import DiffParseError, parse_patch, parse_unified_diff

# Any single source line: no "\n" (it delimits lines) and no trailing "\r"
# (CRLF endings are normalised by design). Form feeds, U+2028, tabs and
# leading "+", "-", "@", "\\" all stay in, since real code contains them.
line_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\n"),
    max_size=30,
).filter(lambda s: not s.endswith("\r"))

op = st.sampled_from([" ", "-", "+"])


@st.composite
def hunks(draw):
    ops = draw(st.lists(st.tuples(op, line_text), min_size=1, max_size=40))
    old_start = draw(st.integers(min_value=1, max_value=10_000))
    new_start = draw(st.integers(min_value=1, max_value=10_000))
    old = [t for k, t in ops if k != "+"]
    new = [t for k, t in ops if k != "-"]
    header = draw(st.sampled_from(["", " def handler():", " class Foo"]))
    body = [k + t for k, t in ops]
    text = f"@@ -{old_start},{len(old)} +{new_start},{len(new)} @@{header}\n" + "\n".join(body)
    return text, ops, old_start, new_start, old, new


@given(hunks())
@settings(max_examples=300, deadline=None)
def test_roundtrip_old_and_new_content(h):
    text, ops, _, _, old, new = h
    fd = parse_patch(text, "src/x.py")
    (hunk,) = fd.hunks
    assert [ln.text for ln in hunk.lines if ln.kind != "+"] == old
    assert [ln.text for ln in hunk.lines if ln.kind != "-"] == new
    assert [(ln.kind, ln.text) for ln in hunk.lines] == list(ops)


@given(hunks())
@settings(max_examples=300, deadline=None)
def test_line_numbers_are_consecutive_from_header(h):
    text, _, old_start, new_start, old, new = h
    (hunk,) = parse_patch(text, "f").hunks
    olds = [ln.old_no for ln in hunk.lines if ln.old_no is not None]
    news = [ln.new_no for ln in hunk.lines if ln.new_no is not None]
    assert olds == list(range(old_start, old_start + len(old)))
    assert news == list(range(new_start, new_start + len(new)))
    for ln in hunk.lines:  # each kind carries exactly the numbers it should
        assert (ln.old_no is None) == (ln.kind == "+")
        assert (ln.new_no is None) == (ln.kind == "-")


@given(hunks())
@settings(max_examples=200, deadline=None)
def test_commentable_and_counts(h):
    text, ops, _, new_start, _, new = h
    fd = parse_patch(text, "f")
    assert fd.commentable_lines == set(range(new_start, new_start + len(new)))
    assert set(fd.added_lines) <= fd.commentable_lines
    assert fd.additions == sum(k == "+" for k, _ in ops)
    assert fd.deletions == sum(k == "-" for k, _ in ops)


@given(hunks())
@settings(max_examples=200, deadline=None)
def test_truncated_hunk_is_rejected(h):
    text, _, _, _, _, _ = h
    cut = text.rsplit("\n", 1)[0]  # drop the last body line
    try:
        parse_patch(cut, "f")
    except DiffParseError:
        return
    raise AssertionError("a hunk shorter than its header must not parse")


@given(hunks(), op.filter(lambda k: k != " "), line_text)
@settings(max_examples=200, deadline=None)
def test_overlong_hunk_is_rejected(h, extra_kind, extra_text):
    text = h[0] + "\n" + extra_kind + extra_text
    try:
        parse_patch(text, "f")
    except DiffParseError:
        return
    raise AssertionError("a hunk longer than its header must not parse")


@given(hunks())
@settings(max_examples=150, deadline=None)
def test_git_diff_block_matches_patch(h):
    text = h[0]
    git = ("diff --git a/src/x.py b/src/x.py\nindex 1111111..2222222 100644\n"
           "--- a/src/x.py\n+++ b/src/x.py\n" + text + "\n")
    (from_git,) = parse_unified_diff(git)
    from_patch = parse_patch(text, "src/x.py")
    assert from_git.path == "src/x.py" and from_git.status == "modified"
    assert from_git.hunks == from_patch.hunks


def test_form_feed_inside_a_line_regression():
    # str.splitlines() used to split on \x0c and broke the hunk; found by the properties above
    fd = parse_patch("@@ -1,2 +1,2 @@\n a\x0cb\n-x\n+y", "f")
    assert fd.added_lines == {2: "y"}
    assert fd.hunks[0].lines[0].text == "a\x0cb"
