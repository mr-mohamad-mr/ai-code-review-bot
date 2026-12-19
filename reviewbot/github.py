"""Minimal async GitHub App client (REST v3).

* App JWT (RS256, 10 min max, iat back-dated 60s for clock skew).
* Installation access tokens, cached until 5 minutes before expiry.
* PR files (paginated), file contents at a ref, raw PR diff.
* Write side: PR reviews with inline comments, review-comment edits,
  issue comments (sticky summary / config errors), check runs.

The transport is injectable so tests run fully offline with
``httpx.MockTransport``.
"""
from __future__ import annotations

import base64
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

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

    async def _send(self, method: str, url: str, installation_id: int | None,
                    json: Any = None) -> httpx.Response:
        r = await self._http.request(method, url, headers=await self._auth(installation_id), json=json)
        self._raise(r)
        return r

    async def _paginate(self, url: str, installation_id: int | None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while page <= self.max_pages:
            r = await self._get(url, installation_id, params={"per_page": 100, "page": page})
            batch = r.json()
            items.extend(batch)
            if len(batch) < 100 or 'rel="next"' not in r.headers.get("link", ""):
                break
            page += 1
        return items

    # ---- API --------------------------------------------------------------
    async def list_pr_files(self, owner: str, repo: str, number: int,
                            installation_id: int | None = None) -> list[dict[str, Any]]:
        return await self._paginate(f"/repos/{owner}/{repo}/pulls/{number}/files", installation_id)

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

    # ---- write side ---------------------------------------------------------
    async def create_review(self, owner: str, repo: str, number: int, *, commit_id: str,
                            body: str, comments: list[dict[str, Any]], event: str = "COMMENT",
                            installation_id: int | None = None) -> dict[str, Any]:
        """One PR review carrying inline comments ({path, line, side, body})."""
        payload: dict[str, Any] = {"commit_id": commit_id, "body": body, "event": event}
        if comments:
            payload["comments"] = comments
        r = await self._send("POST", f"/repos/{owner}/{repo}/pulls/{number}/reviews",
                             installation_id, payload)
        return r.json()

    async def list_review_comments(self, owner: str, repo: str, number: int,
                                   installation_id: int | None = None) -> list[dict[str, Any]]:
        return await self._paginate(f"/repos/{owner}/{repo}/pulls/{number}/comments", installation_id)

    async def update_review_comment(self, owner: str, repo: str, comment_id: int, body: str,
                                    installation_id: int | None = None) -> dict[str, Any]:
        r = await self._send("PATCH", f"/repos/{owner}/{repo}/pulls/comments/{comment_id}",
                             installation_id, {"body": body})
        return r.json()

    async def list_issue_comments(self, owner: str, repo: str, number: int,
                                  installation_id: int | None = None) -> list[dict[str, Any]]:
        return await self._paginate(f"/repos/{owner}/{repo}/issues/{number}/comments", installation_id)

    async def create_issue_comment(self, owner: str, repo: str, number: int, body: str,
                                   installation_id: int | None = None) -> dict[str, Any]:
        r = await self._send("POST", f"/repos/{owner}/{repo}/issues/{number}/comments",
                             installation_id, {"body": body})
        return r.json()

    async def update_issue_comment(self, owner: str, repo: str, comment_id: int, body: str,
                                   installation_id: int | None = None) -> dict[str, Any]:
        r = await self._send("PATCH", f"/repos/{owner}/{repo}/issues/comments/{comment_id}",
                             installation_id, {"body": body})
        return r.json()

    async def create_check_run(self, owner: str, repo: str, payload: dict[str, Any],
                               installation_id: int | None = None) -> dict[str, Any]:
        r = await self._send("POST", f"/repos/{owner}/{repo}/check-runs", installation_id, payload)
        return r.json()

    async def update_check_run(self, owner: str, repo: str, check_run_id: int,
                               payload: dict[str, Any],
                               installation_id: int | None = None) -> dict[str, Any]:
        r = await self._send("PATCH", f"/repos/{owner}/{repo}/check-runs/{check_run_id}",
                             installation_id, payload)
        return r.json()
