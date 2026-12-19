"""Provider registry. Add a provider by registering a factory."""
from __future__ import annotations

from collections.abc import Callable

from .base import ProviderError, ReviewProvider, ReviewRequest, build_messages, parse_findings
from .heuristic import HeuristicProvider
from .openai_compat import OpenAICompatProvider

ProviderFactory = Callable[[], ReviewProvider]


class ProviderRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}
        self._instances: dict[str, ReviewProvider] = {}

    def register(self, name: str, factory: ProviderFactory) -> None:
        self._factories[name] = factory
        self._instances.pop(name, None)

    def names(self) -> list[str]:
        return sorted(self._factories)

    def get(self, name: str) -> ReviewProvider:
        if name not in self._factories:
            raise KeyError(f"unknown provider {name!r}; available: {', '.join(self.names())}")
        if name not in self._instances:
            self._instances[name] = self._factories[name]()
        return self._instances[name]


def default_registry() -> ProviderRegistry:
    reg = ProviderRegistry()
    reg.register("heuristic", HeuristicProvider)
    return reg


__all__ = [
    "HeuristicProvider",
    "OpenAICompatProvider",
    "ProviderError",
    "ProviderRegistry",
    "ReviewProvider",
    "ReviewRequest",
    "build_messages",
    "default_registry",
    "parse_findings",
]
