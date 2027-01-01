"""Unified diff parsing.

GitHub hands us per-file ``patch`` strings (PR files API) or a whole unified
diff (``application/vnd.github.diff``). Both are parsed into ``FileDiff``
objects that know, for every line, its old/new line numbers and whether a
review comment can be anchored to it (only lines present in the new file
inside a hunk: added or context lines).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


class DiffParseError(ValueError):
    pass


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "+", "-", " "
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    header: str = ""
    lines: list[DiffLine] = field(default_factory=list)

    def added(self) -> list[DiffLine]:
        return [ln for ln in self.lines if ln.kind == "+"]


@dataclass
class FileDiff:
    path: str
    old_path: str | None = None
    status: str = "modified"  # added | removed | modified | renamed
    binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def added_lines(self) -> dict[int, str]:
        return {ln.new_no: ln.text for h in self.hunks for ln in h.lines if ln.kind == "+"}

    @property
    def commentable_lines(self) -> set[int]:
        return {ln.new_no for h in self.hunks for ln in h.lines if ln.new_no is not None}

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "+")

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "-")

    @property
    def changed_lines(self) -> int:
        return self.additions + self.deletions

    def render(self, max_lines: int | None = None) -> str:
        """Render hunks with explicit new-file line numbers for an LLM prompt.

        Format per line: ``<new_no or blank>|<kind><text>`` so the model can
        cite exact line numbers instead of counting.
        """
        out: list[str] = []
        count = 0
        for h in self.hunks:
            out.append(f"@@ -{h.old_start},{h.old_len} +{h.new_start},{h.new_len} @@{h.header}")
            for ln in h.lines:
                if max_lines is not None and count >= max_lines:
                    out.append("... (truncated)")
                    return "\n".join(out)
                num = str(ln.new_no) if ln.new_no is not None else ""
                out.append(f"{num:>5}|{ln.kind}{ln.text}")
                count += 1
        return "\n".join(out)


def _split_lines(text: str) -> list[str]:
    """Split diff text on newlines only.

    ``str.splitlines()`` also breaks on form feed, vertical tab, U+2028 and
    other separators that can legitimately appear *inside* a source line
    (form feeds are common in C and Emacs-style Python files), which corrupts
    hunk line counts. Diffs are newline-delimited; a trailing CR (CRLF files)
    is dropped as before.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]


def parse_patch(patch: str, path: str, *, status: str = "modified",
                old_path: str | None = None) -> FileDiff:
    """Parse a single-file patch (hunks only, as the GitHub files API returns)."""
    fd = FileDiff(path=path, old_path=old_path, status=status)
    if patch is None:
        fd.binary = True
        return fd
    fd.hunks = _parse_hunks(_split_lines(patch), path)
    return fd


def _parse_hunks(lines: list[str], path: str) -> list[Hunk]:
    hunks: list[Hunk] = []
    cur: Hunk | None = None
    old_no = new_no = 0
    old_left = new_left = 0
    for raw in lines:
        m = _HUNK_RE.match(raw)
        if m:
            if cur is not None and (old_left > 0 or new_left > 0):
                raise DiffParseError(f"{path}: hunk ended early")
            cur = Hunk(
                old_start=int(m.group(1)),
                old_len=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_len=int(m.group(4)) if m.group(4) is not None else 1,
                header=m.group(5) or "",
            )
            hunks.append(cur)
            old_no, new_no = cur.old_start, cur.new_start
            old_left, new_left = cur.old_len, cur.new_len
            continue
        if cur is None:
            continue  # preamble (diff --git, index, ---/+++) handled elsewhere
        if raw.startswith("\\"):
            continue  # "\ No newline at end of file"
        if old_left == 0 and new_left == 0:
            if raw == "":
                continue  # blank line after a complete hunk
            raise DiffParseError(f"{path}: hunk longer than its header says")
        kind, text = (raw[0], raw[1:]) if raw else (" ", "")
        if kind == "+":
            cur.lines.append(DiffLine("+", text, None, new_no))
            new_no += 1
            new_left -= 1
        elif kind == "-":
            cur.lines.append(DiffLine("-", text, old_no, None))
            old_no += 1
            old_left -= 1
        elif kind == " ":
            cur.lines.append(DiffLine(" ", text, old_no, new_no))
            old_no += 1
            new_no += 1
            old_left -= 1
            new_left -= 1
        else:
            raise DiffParseError(f"{path}: unexpected diff line {raw[:40]!r}")
        if old_left < 0 or new_left < 0:
            raise DiffParseError(f"{path}: hunk longer than its header says")
    if cur is not None and (old_left > 0 or new_left > 0):
        raise DiffParseError(f"{path}: truncated hunk")
    return hunks


def parse_unified_diff(text: str) -> list[FileDiff]:
    """Parse a multi-file ``git diff`` output."""
    files: list[FileDiff] = []
    blocks: list[list[str]] = []
    for raw in _split_lines(text):
        if raw.startswith("diff --git "):
            blocks.append([raw])
        elif blocks:
            blocks[-1].append(raw)
    for block in blocks:
        files.append(_parse_file_block(block))
    return files


_QUOTED = r'"(?:[^"\\]|\\.)*"'
_C_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "\\": 92, '"': 34}


def _unquote_git_path(p: str) -> str:
    """Decode a path git wrapped in double quotes (C-style escapes, octal UTF-8 bytes).

    ``git diff`` (and GitHub's ``.diff`` media type) quote any path containing
    non-ASCII bytes, quotes, backslashes or control characters, e.g.
    ``"a/caf\\303\\251.py"``. Left undecoded, comments would be anchored to a
    path that does not exist in the PR.
    """
    if not (len(p) >= 2 and p.startswith('"') and p.endswith('"')):
        return p
    body, out, i = p[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out += ch.encode("utf-8")
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in "01234567":
            j = i + 1
            while j < len(body) and j < i + 4 and body[j] in "01234567":
                j += 1
            out.append(int(body[i + 1:j], 8) & 0xFF)
            i = j
        elif nxt in _C_ESCAPES:
            out.append(_C_ESCAPES[nxt])
            i += 2
        else:
            out += body[i:i + 2].encode("utf-8")
            i += 2
    return out.decode("utf-8", errors="replace")


def _strip_prefix(p: str) -> str | None:
    p = p.strip()
    if p == "/dev/null":
        return None
    p = _unquote_git_path(p)
    if p[:2] in ("a/", "b/"):
        p = p[2:]
    return p


def _split_header(header: str) -> tuple[str | None, str | None]:
    """Split the ``a/<old> b/<new>`` part of a ``diff --git`` line into two paths.

    Handles quoted paths and paths containing spaces or `` b/``. Rename and
    ``---``/``+++`` lines, when present, still override this best-effort result.
    """
    m = re.match(rf"^({_QUOTED})\s+({_QUOTED})$", header)
    if m:
        return _strip_prefix(m.group(1)), _strip_prefix(m.group(2))
    m = re.match(rf"^({_QUOTED})\s+(.*)$", header) or None
    if m:
        return _strip_prefix(m.group(1)), _strip_prefix(m.group(2))
    m = re.match(rf"^(.*?)\s+({_QUOTED})$", header)
    if m:
        return _strip_prefix(m.group(1)), _strip_prefix(m.group(2))
    # Unquoted and unrenamed: "a/P b/P" has the same P on both sides, even when P has spaces.
    n = (len(header) - 5) // 2
    if n > 0 and len(header) == 2 * n + 5 and header.startswith("a/") and header[2 + n:5 + n] == " b/" \
            and header[2:2 + n] == header[5 + n:]:
        return header[2:2 + n], header[5 + n:]
    if " b/" in header:
        a, b = header.split(" b/", 1)
        return _strip_prefix(a), b
    return None, None


def _parse_file_block(block: list[str]) -> FileDiff:
    header = block[0][len("diff --git "):]
    # best-effort split "a/x b/x" (paths without spaces); refined by ---/+++ or rename lines
    a_path, b_path = _split_header(header)
    status = "modified"
    binary = False
    rename_from = rename_to = None
    i = 1
    body_start = len(block)
    while i < len(block):
        ln = block[i]
        if ln.startswith("@@"):
            body_start = i
            break
        if ln.startswith("new file mode"):
            status = "added"
        elif ln.startswith("deleted file mode"):
            status = "removed"
        elif ln.startswith("rename from "):
            rename_from = _unquote_git_path(ln[len("rename from "):])
            status = "renamed"
        elif ln.startswith("rename to "):
            rename_to = _unquote_git_path(ln[len("rename to "):])
        elif ln.startswith("Binary files ") or ln.startswith("GIT binary patch"):
            binary = True
        elif ln.startswith("--- "):
            a_path = _strip_prefix(ln[4:]) if _strip_prefix(ln[4:]) else a_path
            if ln[4:].strip() == "/dev/null":
                status = "added"
        elif ln.startswith("+++ "):
            if ln[4:].strip() == "/dev/null":
                status = "removed"
            else:
                b_path = _strip_prefix(ln[4:])
        i += 1
    path = rename_to or b_path or a_path or ""
    if status == "removed":
        path = a_path or path
    fd = FileDiff(path=path, old_path=rename_from or (a_path if a_path != path else None),
                  status=status, binary=binary)
    if not binary:
        fd.hunks = _parse_hunks(block[body_start:], path)
    return fd
