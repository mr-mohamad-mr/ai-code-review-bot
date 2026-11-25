import json

from reviewbot.__main__ import main
from tests.conftest import FIX


def test_review_diff_text(capsys):
    code = main(["review-diff", str(FIX / "multi.diff")])
    out = capsys.readouterr().out
    assert code == 1  # major+ findings -> non-zero exit, usable as a CI gate
    assert "app/db.py:25: [critical] [hardcoded-secret]" in out
    assert "app/db.py:5: [major] [py-sql-fstring]" in out


def test_review_diff_json_with_config(capsys, tmp_path):
    cfg = tmp_path / "c.yml"
    cfg.write_text("min_severity: info\n")
    code = main(["review-diff", str(FIX / "multi.diff"), "--config", str(cfg), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "done"
    paths = {(f["path"], f["line"]) for f in data["findings"]}
    assert ("src/b.js", 4) in paths  # console.log in the renamed file, info level
    assert "logo.png" in data["files_skipped"] and "old.txt" in data["files_skipped"]
    assert code == 1
