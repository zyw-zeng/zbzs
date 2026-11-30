"""Select the configured model provider for each workspace decision."""

import os
from collections.abc import Callable

from .adapters.bailian import BailianSelector
from .adapters.deepseek import DeepSeekSelector, SelectorError


class ModelSelectorRouter:
    def __init__(self, default_selector, bailian_factory: Callable[[str], object | None], *,
                 bailian_configured: bool | None = None):
        self._default = default_selector
        self._bailian_factory = bailian_factory
        self._bailian_configured = (bailian_configured if bailian_configured is not None
                                    else bool(os.getenv("ZBZS_BAILIAN_API_KEY", "").strip()))

    @classmethod
    def from_env(cls, *, http_transport=None):
        default = DeepSeekSelector.from_env(http_transport=http_transport)
        return cls(default, lambda app_id: BailianSelector.from_env(app_id, http_transport=http_transport))

    @property
    def configured(self) -> bool:
        return self._default is not None or self._bailian_configured

    async def choose(self, question: str, candidates: list[dict]) -> int | None:
        if self._default is None:
            raise SelectorError("model_unavailable")
        return await self._default.choose(question, candidates)

    async def choose_for(self, provider: str, app_id: str | None,
                         question: str, candidates: list[dict]) -> int | None:
        if provider == "bailian":
            selector = self._bailian_factory((app_id or "").strip()) if app_id else None
            if selector is None:
                raise SelectorError("model_unavailable")
            return await selector.choose(question, candidates)
        return await self.choose(question, candidates)
