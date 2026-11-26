"""A small stateful fake of the GitHub REST API, served through
``httpx.MockTransport`` so the real ``GitHubClient`` and ``ReviewPublisher``
run end to end with no network.

It models what the bot touches: PR files, contents, PR reviews with inline
comments, review-comment edits, issue comments and check runs, plus the
failure modes that matter (422 on unresolvable lines, 403 without
``checks:write``, 5xx).
"""
from __future__ import annotations

import base64
import json
import re

import httpx

BOT = {"login": "reviewbot[bot]", "type": "Bot"}
HUMAN = {"login": "dev1", "type": "User"}


class FakeGitHub:
    def __init__(self, files, configs=None):
        self.files = files
        self.configs = dict(configs or {})
        self.review_comments: list[dict] = []
        self.issue_comments: list[dict] = []
        self.reviews: list[dict] = []
        self.check_runs: dict[int, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.unresolvable: set[tuple[str, int]] = set()
        self.checks_forbidden = False
        self.review_status: int | None = None  # force an error status on review POSTs
        self._id = 1000

    # -- helpers --
    def next_id(self) -> int:
        self._id += 1
        return self._id

    def add_review_comment(self, body, path="app/db.py", line=25, user=BOT, **kw):
        c = {"id": self.next_id(), "body": body, "path": path, "line": line, "user": user, **kw}
        self.review_comments.append(c)
        return c

    def add_issue_comment(self, body, user=BOT):
        c = {"id": self.next_id(), "body": body, "user": user}
        self.issue_comments.append(c)
        return c

    def count(self, method: str, pattern: str) -> int:
        return sum(1 for m, p in self.requests if m == method and re.search(pattern, p))

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    @staticmethod
    def _page(items, req):
        per = int(req.url.params.get("per_page", 30))
        page = int(req.url.params.get("page", 1))
        chunk = items[(page - 1) * per: page * per]
        link = '<https://api.github.com/next>; rel="next"' if page * per < len(items) else ""
        return httpx.Response(200, json=chunk, headers={"link": link})

    # -- routing --
    def handle(self, req: httpx.Request) -> httpx.Response:
        m, path = req.method, req.url.path
        self.requests.append((m, path))
        body = json.loads(req.content) if req.content else None

        if m == "GET" and re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/\d+/files", path):
            return self._page(self.files, req)
        if m == "GET" and (mt := re.fullmatch(r"/repos/[^/]+/[^/]+/contents/(.+)", path)):
            text = self.configs.get(mt.group(1))
            if text is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"type": "file", "encoding": "base64",
                                             "content": base64.b64encode(text.encode()).decode()})

        if re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/\d+/reviews", path) and m == "POST":
            if self.review_status:
                return httpx.Response(self.review_status, json={"message": "boom"})
            for c in body.get("comments", []):
                if (c["path"], c["line"]) in self.unresolvable:
                    return httpx.Response(422, json={"message": "Unprocessable Entity",
                                                     "errors": ["Line could not be resolved"]})
            rid = self.next_id()
            self.reviews.append({"id": rid, **body})
            for c in body.get("comments", []):
                self.add_review_comment(c["body"], c["path"], c["line"], pull_request_review_id=rid,
                                        commit_id=body["commit_id"], side=c.get("side"))
            return httpx.Response(200, json={"id": rid, "state": "COMMENTED"})
        if m == "GET" and re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/\d+/comments", path):
            return self._page(self.review_comments, req)
        if m == "PATCH" and (mt := re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/comments/(\d+)", path)):
            c = next(c for c in self.review_comments if c["id"] == int(mt.group(1)))
            c["body"] = body["body"]
            return httpx.Response(200, json=c)

        if m == "GET" and re.fullmatch(r"/repos/[^/]+/[^/]+/issues/\d+/comments", path):
            return self._page(self.issue_comments, req)
        if m == "POST" and re.fullmatch(r"/repos/[^/]+/[^/]+/issues/\d+/comments", path):
            return httpx.Response(201, json=self.add_issue_comment(body["body"]))
        if m == "PATCH" and (mt := re.fullmatch(r"/repos/[^/]+/[^/]+/issues/comments/(\d+)", path)):
            c = next(c for c in self.issue_comments if c["id"] == int(mt.group(1)))
            c["body"] = body["body"]
            return httpx.Response(200, json=c)

        if re.fullmatch(r"/repos/[^/]+/[^/]+/check-runs(/\d+)?", path):
            if self.checks_forbidden:
                return httpx.Response(403, json={"message": "Resource not accessible by integration"})
            if m == "POST":
                cid = self.next_id()
                run = {"id": cid, **body, "annotations": list((body.get("output") or {}).get("annotations", []))}
                self.check_runs[cid] = run
                return httpx.Response(201, json=run)
            if m == "PATCH":
                run = self.check_runs[int(path.rsplit("/", 1)[1])]
                out = body.get("output") or {}
                run["annotations"].extend(out.get("annotations", []))
                run.update({k: v for k, v in body.items() if k != "output"})
                run["output"] = {**(run.get("output") or {}), **out}
                return httpx.Response(200, json=run)

        return httpx.Response(404, json={"message": f"no fake route for {m} {path}"})
