import base64
import json

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from reviewbot.github import GitHubClient, GitHubError


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return pem, key.public_key()


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_needs_credentials():
    with pytest.raises(ValueError):
        GitHubClient()


def test_app_jwt_claims(keypair):
    pem, pub = keypair
    clock = Clock()
    c = GitHubClient(app_id=123, private_key=pem, clock=clock)
    claims = jwt.decode(c.app_jwt(), pub, algorithms=["RS256"], options={"verify_exp": False,
                                                                         "verify_iat": False})
    assert claims["iss"] == "123"
    assert claims["iat"] == int(clock.t) - 60
    assert claims["exp"] - int(clock.t) <= 600


async def test_installation_token_cached_and_refreshed(keypair):
    pem, _ = keypair
    clock = Clock()
    minted = []

    def handler(req: httpx.Request):
        assert req.url.path == "/app/installations/9/access_tokens"
        assert req.headers["authorization"].startswith("Bearer ey")
        minted.append(1)
        return httpx.Response(201, json={"token": f"ghs_{len(minted)}", "expires_at": iso(clock.t + 3600)})

    c = GitHubClient(app_id=1, private_key=pem, clock=clock, transport=httpx.MockTransport(handler))
    assert await c.installation_token(9) == "ghs_1"
    clock.t += 3000  # still >5 min before expiry
    assert await c.installation_token(9) == "ghs_1"
    clock.t += 400  # inside the 5 minute refresh window
    assert await c.installation_token(9) == "ghs_2"
    assert len(minted) == 2
    await c.aclose()


async def test_list_files_paginates():
    pages = {1: [{"filename": f"f{i}.py", "patch": "@@ -0,0 +1 @@\n+x"} for i in range(100)],
             2: [{"filename": "last.py", "patch": "@@ -0,0 +1 @@\n+y"}]}

    def handler(req):
        assert req.headers["authorization"] == "Bearer tok"
        page = int(req.url.params["page"])
        link = '<https://api.github.com/x?page=2>; rel="next"' if page == 1 else ""
        return httpx.Response(200, json=pages[page], headers={"link": link})

    c = GitHubClient(token="tok", transport=httpx.MockTransport(handler))
    diffs = await c.pr_file_diffs("o", "r", 1)
    assert len(diffs) == 101 and diffs[-1].path == "last.py" and diffs[-1].added_lines == {1: "y"}
    await c.aclose()


async def test_get_file_decodes_and_404_is_none():
    def handler(req):
        if req.url.path.endswith(".ai-review.yml"):
            assert req.url.params["ref"] == "abc"
            return httpx.Response(200, json={"type": "file", "encoding": "base64",
                                             "content": base64.b64encode(b"provider: heuristic\n").decode()})
        return httpx.Response(404, json={"message": "Not Found"})

    c = GitHubClient(token="t", transport=httpx.MockTransport(handler))
    assert await c.get_file("o", "r", ".ai-review.yml", "abc") == "provider: heuristic\n"
    assert await c.get_file("o", "r", "missing.yml", "abc") is None
    await c.aclose()


async def test_errors_raise_with_status():
    c = GitHubClient(token="t", transport=httpx.MockTransport(
        lambda req: httpx.Response(403, json={"message": "Resource not accessible"})))
    with pytest.raises(GitHubError) as ei:
        await c.list_pr_files("o", "r", 1)
    assert ei.value.status == 403
    await c.aclose()


async def test_raw_diff_uses_diff_media_type():
    def handler(req):
        assert req.headers["accept"] == "application/vnd.github.diff"
        return httpx.Response(200, text="diff --git a/x b/x\n")

    c = GitHubClient(token="t", transport=httpx.MockTransport(handler))
    assert (await c.get_pr_diff("o", "r", 3)).startswith("diff --git")
    await c.aclose()


async def test_app_auth_requires_installation_id(keypair):
    pem, _ = keypair
    c = GitHubClient(app_id=1, private_key=pem, transport=httpx.MockTransport(
        lambda req: httpx.Response(500)))
    with pytest.raises(ValueError, match="installation_id"):
        await c.list_pr_files("o", "r", 1)
    await c.aclose()


def test_app_jwt_without_credentials_raises():
    c = GitHubClient(token="t")
    with pytest.raises(ValueError, match="app credentials"):
        c.app_jwt()


async def test_get_file_directory_listing_is_none():
    c = GitHubClient(token="t", transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json=[{"type": "file", "name": "a"}])))
    assert await c.get_file("o", "r", "docs", "main") is None
    await c.aclose()


async def test_get_file_returns_plain_content_when_not_base64():
    c = GitHubClient(token="t", transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"type": "file", "content": "raw text"})))
    assert await c.get_file("o", "r", "a.txt", "main") == "raw text"
    await c.aclose()


async def test_get_file_reraises_non_404_errors():
    c = GitHubClient(token="t", transport=httpx.MockTransport(
        lambda req: httpx.Response(500, json={"message": "boom"})))
    with pytest.raises(GitHubError) as ei:
        await c.get_file("o", "r", "a.txt", "main")
    assert ei.value.status == 500
    await c.aclose()


async def test_error_with_non_json_body_uses_text():
    c = GitHubClient(token="t", transport=httpx.MockTransport(
        lambda req: httpx.Response(502, text="Bad Gateway")))
    with pytest.raises(GitHubError) as ei:
        await c.list_pr_files("o", "r", 1)
    assert ei.value.status == 502
    assert "Bad Gateway" in str(ei.value)
    await c.aclose()
