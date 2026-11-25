import pytest

from reviewbot.config import ConfigError, RepoConfig, glob_match, load_config
from reviewbot.models import Severity


@pytest.mark.parametrize("pattern,path,expected", [
    ("*.py", "a.py", True),
    ("*.py", "pkg/mod/a.py", True),
    ("*.py", "a.pyc", False),
    ("src/*.py", "src/a.py", True),
    ("src/*.py", "src/sub/a.py", False),
    ("src/**/*.py", "src/a.py", True),
    ("src/**/*.py", "src/x/y/a.py", True),
    ("dist/**", "dist/a/b.js", True),
    ("dist/**", "src/dist/a.js", False),
    ("docs/", "docs/a/b.md", True),
    ("**", "anything/at/all", True),
    ("file?.txt", "file1.txt", True),
    ("file[0-9].txt", "file7.txt", True),
    ("file[!0-9].txt", "file7.txt", False),
    ("**/*.lock", "poetry.lock", True),
])
def test_glob(pattern, path, expected):
    assert glob_match(pattern, path) is expected


def test_defaults_when_missing():
    assert load_config(None) == RepoConfig()
    assert load_config("   ") == RepoConfig()
    assert load_config("# only a comment\n") == RepoConfig()


def test_full_config():
    cfg = load_config("""
provider: OpenAI
model: llama3
min_severity: high
max_comments: 5
include: ["src/**"]
exclude: ["src/gen/**"]
instructions: be strict
rules: {disable: [todo-comment]}
""")
    assert cfg.provider == "openai" and cfg.model == "llama3"
    assert cfg.min_severity is Severity.CRITICAL
    assert cfg.rules.disable == ["todo-comment"]
    assert cfg.path_allowed("src/app.py") == (True, "")
    assert cfg.path_allowed("src/gen/x.py")[0] is False
    assert cfg.path_allowed("tests/x.py") == (False, "not included")


def test_default_excludes_and_opt_out():
    assert RepoConfig().path_allowed("web/package-lock.json")[0] is False
    cfg = load_config("use_default_excludes: false")
    assert cfg.path_allowed("web/package-lock.json")[0] is True


@pytest.mark.parametrize("text", [
    "provider: [x",            # bad yaml
    "- a\n- b",                 # not a mapping
    "unknown_key: 1",           # extra forbidden
    "max_files: 0",             # bounds
    "min_severity: extreme",    # bad enum
    "provider: 'bad name!'",    # bad provider name
])
def test_invalid_configs(text):
    with pytest.raises(ConfigError):
        load_config(text)
