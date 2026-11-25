import pytest

from reviewbot.diff import DiffParseError, parse_patch, parse_unified_diff
from tests.conftest import FIX


@pytest.fixture(scope="module")
def files():
    return {f.path: f for f in parse_unified_diff((FIX / "multi.diff").read_text())}


def test_all_files_found(files):
    assert set(files) == {"app/db.py", "README.md", "old.txt", "src/b.js", "logo.png"}


def test_modified_line_numbers(files):
    db = files["app/db.py"]
    assert db.status == "modified"
    assert db.added_lines == {
        2: "import pickle",
        5: "    cur = conn.execute(f\"SELECT * FROM users WHERE name = '{name}'\")",
        6: "    return cur.fetchone()",
        25: 'API_KEY = "sk-live-abcdef1234567890"',
    }
    assert db.additions == 4 and db.deletions == 1


def test_second_hunk_offsets(files):
    h = files["app/db.py"].hunks[1]
    assert (h.old_start, h.old_len, h.new_start, h.new_len) == (20, 3, 22, 4)
    assert h.header.strip() == "def close(conn):"
    assert [ln.new_no for ln in h.lines] == [22, 23, 24, 25]


def test_commentable_includes_context(files):
    db = files["app/db.py"]
    assert {1, 3, 4, 7, 22, 23, 24}.issubset(db.commentable_lines)
    assert 2 in db.commentable_lines


def test_new_file_and_no_newline_marker(files):
    rd = files["README.md"]
    assert rd.status == "added"
    assert rd.added_lines == {1: "# Demo", 2: "Hello"}


def test_deleted_file(files):
    old = files["old.txt"]
    assert old.status == "removed"
    assert old.added_lines == {} and old.deletions == 2


def test_rename(files):
    js = files["src/b.js"]
    assert js.status == "renamed" and js.old_path == "src/a.js"
    assert js.added_lines == {4: "  console.log(x);"}


def test_binary(files):
    assert files["logo.png"].binary and files["logo.png"].hunks == []


def test_parse_patch_none_is_binary():
    assert parse_patch(None, "big.bin").binary


def test_hunk_without_lengths():
    fd = parse_patch("@@ -1 +1 @@\n-a\n+b", "x.txt")
    assert fd.added_lines == {1: "b"}


def test_truncated_hunk_raises():
    with pytest.raises(DiffParseError):
        parse_patch("@@ -1,3 +1,3 @@\n a\n-b\n+c", "x.txt")


def test_overlong_hunk_raises():
    with pytest.raises(DiffParseError):
        parse_patch("@@ -1,1 +1,1 @@\n-a\n+b\n+c", "x.txt")


def test_garbage_line_raises():
    with pytest.raises(DiffParseError):
        parse_patch("@@ -1,1 +1,1 @@\n?a", "x.txt")


def test_render_has_new_line_numbers(files):
    out = files["app/db.py"].render()
    assert "    2|+import pickle" in out
    assert "     |-    return conn.execute" in out


def test_render_truncates(files):
    out = files["app/db.py"].render(max_lines=2)
    assert out.endswith("... (truncated)")
