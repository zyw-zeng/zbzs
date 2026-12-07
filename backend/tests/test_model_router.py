import asyncio
import json

import pytest

from app.adapters.deepseek import SelectorError
from app.model_router import BAILIAN, ModelSelectorRouter, _narration_from_text

CANDIDATES = [{"id": 1, "topic": "收纳", "keywords": ["折叠"]},
              {"id": 2, "topic": "材质", "keywords": ["铝合金"]}]


class FakeChat:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def chat(self, system, user, json_mode=True, max_tokens=64, **kwargs):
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


def test_narration_validator_accepts_complete_spoken_script():
    text = "欢迎来到直播间，今天和大家介绍这款商品。" + ("它采用低温慢煮工艺，打开就能吃，适合工作日加餐。" * 8)
    narration, angle, emotion, segments = _narration_from_text(json.dumps({"text": text, "angle": "便捷即食", "emotion": "excited"}, ensure_ascii=False))
    assert narration == text and angle == "便捷即食" and emotion == "excited" and segments == []


def test_generate_narration_sends_confirmed_knowledge():
    text = "欢迎来到直播间，今天和大家介绍这款商品。" + ("它采用低温慢煮工艺，打开就能吃，适合工作日加餐。" * 8)
    chat = FakeChat(json.dumps({"text": text, "angle": "便捷即食"}, ensure_ascii=False))
    router = ModelSelectorRouter({BAILIAN: chat})
    asyncio.run(router.generate_narration(
        "轻燃派鸡胸肉", "低温慢煮，打开即食。", 1,
        knowledge={"selling_points": ["低温慢煮"], "usage": "打开即食"},
    ))
    payload = json.loads(chat.calls[0][1])
    assert payload["knowledge"]["selling_points"] == ["低温慢煮"]


@pytest.mark.parametrize("text", [
    "一、营养成分与控卡数据\n" + "这款商品适合日常使用。" * 30,
    "这款商品很好用（解决怕胖痛点）。" + "欢迎来到直播间。" * 30,
])
def test_narration_validator_rejects_editorial_content(text):
    with pytest.raises(SelectorError, match="^model_invalid_result$"):
        _narration_from_text(json.dumps({"text": text, "angle": ""}, ensure_ascii=False))
