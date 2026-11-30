import asyncio

import pytest

from app.adapters.deepseek import SelectorError
from app.model_router import ModelSelectorRouter


class Selector:
    def __init__(self, value):
        self.value = value
        self.calls = []

    async def choose(self, question, candidates):
        self.calls.append((question, candidates))
        return self.value


def test_workspace_provider_selects_bailian_only_when_enabled():
    default = Selector(1)
    bailian = Selector(2)
    router = ModelSelectorRouter(default, lambda app_id: bailian if app_id == "app-1" else None)

    assert asyncio.run(router.choose_for("none", None, "q", [])) == 1
    assert asyncio.run(router.choose_for("bailian", "app-1", "q", [])) == 2
    with pytest.raises(SelectorError, match="^model_unavailable$"):
        asyncio.run(router.choose_for("bailian", "missing", "q", []))


def test_router_reports_configuration_without_calling_provider():
    router = ModelSelectorRouter(None, lambda _app_id: None, bailian_configured=True)
    assert router.configured is True
    with pytest.raises(SelectorError, match="^model_unavailable$"):
        asyncio.run(router.choose("q", []))
