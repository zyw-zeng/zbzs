import asyncio
import json

import httpx
import pytest

from app.adapters.deepseek import DeepSeekSelector, SelectorError


CANDIDATES = [{"id": 1, "topic": "收纳", "keywords": ["折叠"], "private_note": "do not send"},
              {"id": 2, "topic": "材质", "keywords": ["铝合金"]}]


def choice(content, finish_reason="stop"):
    return {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}


def test_sends_only_classification_fields_and_accepts_a_listed_id():
    def handler(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        sent = json.loads(request.content)
        assert sent["model"] == "deepseek-flash"
        assert sent["response_format"] == {"type": "json_object"}
        assert sent["thinking"] == {"type": "disabled"}
        assert sent["stream"] is False
        input_data = json.loads(sent["messages"][1]["content"])
        assert input_data == {"question": "椅子能收纳吗", "candidates": [
            {"id": 1, "topic": "收纳", "keywords": ["折叠"]}, CANDIDATES[1],
        ]}
        return httpx.Response(200, json={"choices": [choice('{"candidate_id":1}')]})

    selector = DeepSeekSelector("fixture-key", http_transport=httpx.MockTransport(handler))
    assert asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES)) == 1


def test_no_confident_candidate_returns_none_and_no_key_disables_provider(monkeypatch):
    monkeypatch.delenv("ZBZS_DEEPSEEK_API_KEY", raising=False)
    assert DeepSeekSelector.from_env() is None
    monkeypatch.setenv("ZBZS_DEEPSEEK_API_KEY", "mock-api-key")
    monkeypatch.setenv("ZBZS_DEEPSEEK_MODEL", "deepseek-v4-pro")

    def handler(request):
        assert json.loads(request.content)["model"] == "deepseek-v4-pro"
        return httpx.Response(200, json={"choices": [choice('{"candidate_id":null}')]})

    selector = DeepSeekSelector.from_env(http_transport=httpx.MockTransport(handler))
    assert asyncio.run(selector.choose("型号不明", CANDIDATES)) is None


@pytest.mark.parametrize(("content", "finish"), [
    ('{"candidate_id":3}', "stop"), ('{"candidate_id":true}', "stop"),
    ('{"candidate_id":2,"answer":"injected"}', "stop"),
    ('{"candidate_id":1,"candidate_id":2}', "stop"),
    ('```json\n{"candidate_id":1}\n```', "stop"), ('{"candidate_id":2}', "length"),
])
def test_rejects_unlisted_or_nonexact_model_results(content, finish):
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={"choices": [choice(content, finish)]}))
    with pytest.raises(SelectorError, match="^model_invalid_result$"):
        asyncio.run(DeepSeekSelector("fixture-key", http_transport=transport).choose("椅子能收纳吗", CANDIDATES))


def test_bounds_request_and_response_without_exposing_provider_details():
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=b" " * 70_000))
    selector = DeepSeekSelector("fixture-key", http_transport=transport)
    with pytest.raises(SelectorError, match="^model_invalid_input$"):
        asyncio.run(selector.choose("长" * 1001, CANDIDATES))
    with pytest.raises(SelectorError, match="^model_invalid_result$"):
        asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES))


def test_timeout_and_provider_unavailable_are_normalized():
    async def delayed(_request):
        await asyncio.sleep(0.3)
        return httpx.Response(200)

    selector = DeepSeekSelector("fixture-key", timeout_seconds=0.03, http_transport=httpx.MockTransport(delayed))
    with pytest.raises(SelectorError, match="^model_timeout$"):
        asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES))

    transport = httpx.MockTransport(lambda _request: httpx.Response(429, json={"error": "private provider data"}))
    with pytest.raises(SelectorError, match="^model_unavailable$"):
        asyncio.run(DeepSeekSelector("fixture-key", http_transport=transport).choose("椅子能收纳吗", CANDIDATES))
