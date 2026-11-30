import asyncio
import json

import httpx
import pytest

from app.adapters.bailian import BailianSelector
from app.adapters.deepseek import SelectorError


CANDIDATES = [{"id": 1, "topic": "收纳", "keywords": ["折叠"], "private_note": "do not send"},
              {"id": 2, "topic": "材质", "keywords": ["铝合金"]}]


def test_sends_bailian_application_prompt_and_accepts_listed_id():
    def handler(request):
        assert str(request.url) == "https://dashscope.test/api/v1/apps/app-test-001/completion"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        sent = json.loads(request.content)
        assert sent["parameters"] == {"incremental_output": False}
        assert '"candidate_id":null' in sent["input"]["prompt"]
        assert '"private_note"' not in sent["input"]["prompt"]
        assert '"question":"椅子能收纳吗"' in sent["input"]["prompt"]
        return httpx.Response(200, json={"output": {"finish_reason": "stop", "reject_status": False,
                                                     "text": '{"candidate_id":1}'}})

    selector = BailianSelector("fixture-key", "app-test-001", endpoint="https://dashscope.test",
                               http_transport=httpx.MockTransport(handler))
    assert asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES)) == 1


def test_from_env_requires_key_and_uses_app_specific_endpoint(monkeypatch):
    monkeypatch.delenv("ZBZS_BAILIAN_API_KEY", raising=False)
    assert BailianSelector.from_env("app-test-001") is None
    monkeypatch.setenv("ZBZS_BAILIAN_API_KEY", "fixture-key")
    monkeypatch.setenv("ZBZS_BAILIAN_ENDPOINT", "https://dashscope.test")
    selector = BailianSelector.from_env("app-test-001", http_transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"output": {"finish_reason": "stop", "reject_status": False,
                                                               "text": '{"candidate_id":null}'}})))
    assert selector is not None
    assert asyncio.run(selector.choose("型号不明", CANDIDATES)) is None


@pytest.mark.parametrize("text", ['{"candidate_id":3}', '{"candidate_id":true}',
                                   '{"candidate_id":1,"answer":"injected"}',
                                   '{"candidate_id":1,"candidate_id":2}', '```json\n{"candidate_id":1}\n```'])
def test_rejects_unlisted_or_nonexact_results(text):
    transport = httpx.MockTransport(lambda _request: httpx.Response(
        200, json={"output": {"finish_reason": "stop", "reject_status": False, "text": text}}))
    with pytest.raises(SelectorError, match="^model_invalid_result$"):
        asyncio.run(BailianSelector("fixture-key", "app-test-001", endpoint="https://dashscope.test",
                                    http_transport=transport).choose("椅子能收纳吗", CANDIDATES))


def test_normalizes_timeout_provider_failure_and_invalid_response():
    async def delayed(_request):
        await asyncio.sleep(0.3)
        return httpx.Response(200)

    selector = BailianSelector("fixture-key", "app-test-001", endpoint="https://dashscope.test",
                               timeout_seconds=0.03, http_transport=httpx.MockTransport(delayed))
    with pytest.raises(SelectorError, match="^model_timeout$"):
        asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES))

    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=b"{}"))
    with pytest.raises(SelectorError, match="^model_invalid_result$"):
        asyncio.run(BailianSelector("fixture-key", "app-test-001", endpoint="https://dashscope.test",
                                    http_transport=transport).choose("椅子能收纳吗", CANDIDATES))


def test_rejects_invalid_endpoint_and_app_id_without_network():
    transport = httpx.MockTransport(lambda _request: (_ for _ in ()).throw(AssertionError("network call")))
    selector = BailianSelector("fixture-key", "bad/app", endpoint="http://dashscope.test", http_transport=transport)
    with pytest.raises(SelectorError, match="^model_unavailable$"):
        asyncio.run(selector.choose("椅子能收纳吗", CANDIDATES))
