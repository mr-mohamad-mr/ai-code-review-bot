"""Provider for any OpenAI-compatible Chat Completions endpoint.

Works with OpenAI, Azure-style proxies, OpenRouter, or a local Ollama /
llama.cpp / vLLM server (``base_url=http://localhost:11434/v1``), so the bot
can run on a free local model.
"""
from __future__ import annotations

import httpx

from ..models import Finding
from .base import ProviderError, ReviewRequest, build_messages, parse_findings


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, *, api_key: str | None, base_url: str = "https://api.openai.com/v1",
                 model: str = "gpt-4o-mini", timeout: float = 60.0,
                 transport: httpx.AsyncBaseTransport | None = None, json_mode: bool = True):
        self.model = model
        self.json_mode = json_mode
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), headers=headers,
                                       timeout=timeout, transport=transport)
        self.last_invalid = 0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def review(self, request: ReviewRequest) -> list[Finding]:
        body = {"model": request.model or self.model, "temperature": 0,
                "messages": build_messages(request)}
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            r = await self._http.post("/chat/completions", json=body)
        except httpx.HTTPError as e:
            raise ProviderError(f"request failed: {e}") from e
        if r.status_code >= 400:
            raise ProviderError(f"provider HTTP {r.status_code}: {r.text[:200]}")
        try:
            content = r.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ProviderError("unexpected provider response shape") from e
        findings, self.last_invalid = parse_findings(content, self.name)
        return findings
