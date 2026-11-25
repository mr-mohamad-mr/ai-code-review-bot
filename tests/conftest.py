import json
from pathlib import Path

import pytest

from reviewbot.diff import FileDiff, parse_patch

FIX = Path(__file__).parent / "fixtures"


def load_json(name):
    return json.loads((FIX / name).read_text())


class FakeSource:
    """In-memory PRSource built from the PR-files fixture."""

    def __init__(self, files=None, configs=None):
        self.files_json = files if files is not None else load_json("pr_files.json")
        self.configs = configs or {}
        self.calls = []

    async def get_file(self, owner, repo, path, ref, installation_id=None):
        self.calls.append(("get_file", path, ref))
        return self.configs.get(path)

    async def pr_file_diffs(self, owner, repo, number, installation_id=None) -> list[FileDiff]:
        self.calls.append(("files", number))
        return [parse_patch(f.get("patch"), f["filename"], status=f.get("status", "modified"),
                            old_path=f.get("previous_filename")) for f in self.files_json]


@pytest.fixture
def fake_source():
    return FakeSource()


@pytest.fixture
def pr_payload():
    return load_json("pr_opened.json")
