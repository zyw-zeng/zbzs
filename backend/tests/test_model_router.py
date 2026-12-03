import asyncio

import pytest

from app.adapters.deepseek import SelectorError
from app.model_router import BAILIAN, ModelSelectorRouter

CANDIDATES = [{"id": 1, "topic": "收纳", "keywords": ["折叠"]},
              {"id": 2, "topic": "材质", "keywords": ["铝合金"]}]


class FakeChat:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def chat(self, system, user, json_mode=True, max_tokens=64):
        self.calls.append((system, user))
        return self.result


def test_choose_returns_selected_candidate_id():
    router = ModelSelectorRouter({BAILIAN: FakeChat('{"candidate_id": 2}')})
    assert asyncio.run(router.choose("轻行椅是什么材质", CANDIDATES)) == 2


def test_choose_for_falls_back_to_configured_provider():
    bailian = FakeChat('{"candidate_id": 1}')
    router = ModelSelectorRouter({BAILIAN: bailian})
    assert asyncio.run(router.choose_for(BAILIAN, None, "q", CANDIDATES)) == 1
    # 未配置的供应商名回退到首选已配置供应商
    assert asyncio.run(router.choose_for("deepseek", None, "q", CANDIDATES)) == 1


def test_unconfigured_router_reports_not_configured():
    router = ModelSelectorRouter({})
    assert router.configured is False
    with pytest.raises(SelectorError, match="^model_unavailable$"):
        asyncio.run(router.choose("q", CANDIDATES))
