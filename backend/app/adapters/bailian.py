"""Use a Bailian application to select a supplied candidate ID."""

import asyncio
import json
import math
import os
import re
from urllib.parse import urlsplit

import httpx

from .deepseek import SelectorError, _json_object, _selection_input


_ENDPOINT = "https://dashscope.aliyuncs.com"
_DEFAULT_TIMEOUT = 1.2
_MAX_REQUEST_BYTES = 40 * 1024
_MAX_RESPONSE_BYTES = 16 * 1024
_APP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


def _endpoint(value: str) -> httpx.URL | None:
    if re.search(r"[\s\\#\x00-\x1f\x7f]", value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return None
        return httpx.URL(value.rstrip("/"))
    except (ValueError, httpx.InvalidURL):
        return None


def _selected_id(raw: bytearray, candidate_ids: set[int]) -> int | None:
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
        output = result.get("output") if isinstance(result, dict) else None
        if not isinstance(output, dict) or output.get("finish_reason") != "stop" or output.get("reject_status"):
            raise ValueError
        text = output.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 256:
            raise ValueError
        selected = json.loads(text, object_pairs_hook=_json_object)
        if not isinstance(selected, dict) or set(selected) != {"candidate_id"}:
            raise ValueError
        candidate_id = selected["candidate_id"]
        if candidate_id is not None and (type(candidate_id) is not int or candidate_id not in candidate_ids):
            raise ValueError
        return candidate_id
    except (ValueError, RecursionError):
        raise SelectorError("model_invalid_result") from None


class BailianSelector:
    """Call a published Bailian application with a bounded candidate prompt."""

    def __init__(
        self,
        api_key: str,
        app_id: str,
        *,
        endpoint: str = _ENDPOINT,
        timeout_seconds: float = _DEFAULT_TIMEOUT,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._api_key = api_key.strip()
        self._app_id = app_id.strip()
        self._endpoint = endpoint.rstrip("/")
        self._timeout = timeout_seconds
        self._transport = http_transport

    @classmethod
    def from_env(cls, app_id: str, *, http_transport: httpx.AsyncBaseTransport | None = None) -> "BailianSelector | None":
        api_key = os.getenv("ZBZS_BAILIAN_API_KEY", "").strip()
        if not api_key or not app_id.strip():
            return None
        return cls(api_key, app_id, endpoint=os.getenv("ZBZS_BAILIAN_ENDPOINT", _ENDPOINT),
                   http_transport=http_transport)

    async def choose(self, question: str, candidates: list[dict]) -> int | None:
        data, candidate_ids = _selection_input(question, candidates)
        if not candidate_ids:
            return None
        if (
            not re.fullmatch(r"[!-~]{1,512}", self._api_key)
            or not _APP_ID.fullmatch(self._app_id)
            or _endpoint(self._endpoint) is None
            or not math.isfinite(self._timeout)
            or self._timeout <= 0
        ):
            raise SelectorError("model_unavailable")

        prompt = (
            "你是直播商品问题的候选项分类器。只根据下面 JSON 中的问题、主题和关键词选择一个候选。"
            '没有明确匹配时返回 {"candidate_id":null}。只返回 JSON 对象，不要附加文字。\n'
            + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        )
        payload = {"input": {"prompt": prompt}, "parameters": {"incremental_output": False}}
        try:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except UnicodeEncodeError:
            raise SelectorError("model_invalid_input") from None
        if len(body) > _MAX_REQUEST_BYTES:
            raise SelectorError("model_invalid_input")

        response_body = bytearray()
        url = f"{self._endpoint}/api/v1/apps/{self._app_id}/completion"
        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(
                    timeout=self._timeout, transport=self._transport, trust_env=False, follow_redirects=False,
                ) as client:
                    async with client.stream(
                        "POST", url, content=body,
                        headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                    ) as response:
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes():
                            if len(response_body) + len(chunk) > _MAX_RESPONSE_BYTES:
                                raise SelectorError("model_invalid_result")
                            response_body.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise SelectorError("model_timeout") from None
        except httpx.HTTPError:
            raise SelectorError("model_unavailable") from None
        return _selected_id(response_body, candidate_ids)
