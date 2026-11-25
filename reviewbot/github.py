"""Minimal async GitHub App client (REST v3).

* App JWT (RS256, 10 min max, iat back-dated 60s for clock skew).
* Installation access tokens, cached until 5 minutes before expiry.
* PR files (paginated), file contents at a ref, raw PR diff.

The transport is injectable so tests run fully offline with
``httpx.MockTransport``.
"""
from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import httpx
import jwt

from .diff import FileDiff, parse_patch

API = "https://api.github.com"
ACCEPT = "application/vnd.github+json"
API_VERSION = "2022-11-28"


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


@dataclass
class _Token:
    value: str
    expires_at: float


class GitHubClient:
    def __init__(self, *, app_id: str | int | None = None, private_key: str | None = None,
                 token: str | None = None, base_url: str = API,
                 transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], float] = time.time, max_pages: int = 30):
        if not token and not (app_id and private_key):
            raise ValueError("need either a token or app_id + private_key")
        self.app_id = str(app_id) if app_id else None
        self.private_key = private_key
        self.static_token = token
        self.clock = clock
        self.max_pages = max_pages
        self._tokens: dict[int, _Token] = {}
        self._http = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=30,
                                       headers={"Accept": ACCEPT,
                                                "X-GitHub-Api-Version": API_VERSION,
                                                "User-Agent": "ai-code-review-bot"})

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---- auth -------------------------------------------------------------
    def app_jwt(self) -> str:
        if not (self.app_id and self.private_key):
            raise ValueError("app credentials not configured")
        now = int(self.clock())
        return jwt.encode({"iat": now - 60, "exp": now + 9 * 60, "iss": self.app_id},
                          self.private_key, algorithm="RS256")

    async def installation_token(self, installation_id: int) -> str:
        cached = self._tokens.get(installation_id)
        if cached and cached.expires_at - 300 > self.clock():
            return cached.value
        r = await self._http.post(f"/app/installations/{installation_id}/access_tokens",
                                  headers={"Authorization": f"Bearer {self.app_jwt()}"})
        self._raise(r)
        data = r.json()
        exp = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
        self._tokens[installation_id] = _Token(data["token"], exp)
        return data["token"]

    async def _auth(self, installation_id: int | None) -> dict[str, str]:
        if self.static_token:
            return {"Authorization": f"Bearer {self.static_token}"}
        if installation_id is None:
            raise ValueError("installation_id required for app auth")
        return {"Authorization": f"Bearer {await self.installation_token(installation_id)}"}

    # ---- helpers ----------------------------------------------------------
    @staticmethod
    def _raise(r: httpx.Response) -> None:
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise GitHubError(r.status_code, msg[:300])

    async def _get(self, url: str, installation_id: int | None, **kw: Any) -> httpx.Response:
        headers = {**(await self._auth(installation_id)), **kw.pop("headers", {})}
        r = await self._http.get(url, headers=headers, **kw)
        self._raise(r)
        return r

    # ---- API --------------------------------------------------------------
    async def list_pr_files(self, owner: str, repo: str, number: int,
                            installation_id: int | None = None) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        page = 1
        while page <= self.max_pages:
            r = await self._get(f"/repos/{owner}/{repo}/pulls/{number}/files",
                                installation_id, params={"per_page": 100, "page": page})
            batch = r.json()
            files.extend(batch)
            if len(batch) < 100 or 'rel="next"' not in r.headers.get("link", ""):
                break
            page += 1
        return files

    async def pr_file_diffs(self, owner: str, repo: str, number: int,
                            installation_id: int | None = None) -> list[FileDiff]:
        out = []
        for f in await self.list_pr_files(owner, repo, number, installation_id):
            out.append(parse_patch(f.get("patch"), f["filename"], status=f.get("status", "modified"),
                                   old_path=f.get("previous_filename")))
        return out

    async def get_pr_diff(self, owner: str, repo: str, number: int,
                          installation_id: int | None = None) -> str:
        r = await self._get(f"/repos/{owner}/{repo}/pulls/{number}", installation_id,
                            headers={"Accept": "application/vnd.github.diff"})
        return r.text

    async def get_file(self, owner: str, repo: str, path: str, ref: str,
                       installation_id: int | None = None) -> str | None:
        """File text at ``ref``, or None if it does not exist."""
        try:
            r = await self._get(f"/repos/{owner}/{repo}/contents/{path}", installation_id,
                                params={"ref": ref})
        except GitHubError as e:
            if e.status == 404:
                return None
            raise
        data = r.json()
        if isinstance(data, list) or data.get("type") != "file":
            return None
        if data.get("encoding") == "base64":
            return base64.b64decode(data.get("content", "")).decode("utf-8", errors="replace")
        return data.get("content")
