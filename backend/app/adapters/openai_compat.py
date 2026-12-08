"""通用 OpenAI 兼容 Chat Completions 适配器（多供应商大模型）。

支持任意 OpenAI 兼容的大模型供应商（百炼 DashScope 兼容模式、DeepSeek、Moonshot 等），
endpoint / model 参数化。用于候选选择（选编号）与讲解话术生成。
"""

import asyncio
import json
import math
import os
import re
from urllib.parse import urlsplit

import httpx

_DEFAULT_TIMEOUT = 1.2
_MAX_REQUEST_BYTES = 40 * 1024
_MAX_RESPONSE_BYTES = 64 * 1024
_API_KEY = re.compile(r"[!-~]{1,512}")
_MODEL = re.compile(r"[A-Za-z0-9_.:/\-]{1,80}")


class ChatModelError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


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


def _json_object(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return result


def _response_text(raw: bytearray) -> str:
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
        choices = result.get("choices") if isinstance(result, dict) else None
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            raise ValueError
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ValueError
        content = message.get("content")
        # 完整话术正文会在 segments 中重复携带，合法 JSON 可能超过 4096 个字符。
        if not isinstance(content, str) or not 1 <= len(content) <= 16000:
            raise ValueError
        return content
    except (ValueError, RecursionError):
        raise ChatModelError("model_invalid_result") from None


class OpenAICompatChat:
    """OpenAI 兼容 Chat Completions 客户端，endpoint / model 参数化支持多供应商。"""

    def __init__(
        self,
        api_key: str,
        endpoint: str,
        model: str,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._api_key = api_key.strip()
        self._endpoint = endpoint.rstrip("/")
        self._model = model.strip()
        self._timeout = timeout_seconds
        self._transport = http_transport

    @classmethod
    def from_env(
        cls,
        api_key_env: str,
        endpoint_env: str,
        model_env: str,
        default_endpoint: str,
        default_model: str,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> "OpenAICompatChat | None":
        api_key = os.getenv(api_key_env, "").strip()
        if not api_key:
            return None
        endpoint = os.getenv(endpoint_env, "").strip() or default_endpoint
        model = os.getenv(model_env, "").strip() or default_model
        return cls(api_key, endpoint, model, http_transport=http_transport)

    def reconfigure(self, api_key: str | None = None, endpoint: str | None = None,
                    model: str | None = None) -> None:
        if api_key is not None:
            self._api_key = api_key.strip()
        if endpoint is not None:
            self._endpoint = endpoint.strip().rstrip("/")
        if model is not None:
            self._model = model.strip()

    @property
    def configured(self) -> bool:
        return bool(self._api_key and self._endpoint and self._model)

    @property
    def cache_profile(self) -> str:
        return f"{self._endpoint}|{self._model}"

    async def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        max_tokens: int = 512,
        timeout_seconds: float | None = None,
        model: str | None = None,
    ) -> str:
        effective_model = (model or "").strip() or self._model
        if (
            not _API_KEY.fullmatch(self._api_key)
            or not _MODEL.fullmatch(effective_model)
            or _endpoint(self._endpoint) is None
            or not math.isfinite(self._timeout)
            or self._timeout <= 0
        ):
            raise ChatModelError("model_unavailable")

        payload: dict = {
            "model": effective_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except UnicodeEncodeError:
            raise ChatModelError("model_invalid_input") from None
        if len(body) > _MAX_REQUEST_BYTES:
            raise ChatModelError("model_invalid_input")

        response_body = bytearray()
        timeout = timeout_seconds if timeout_seconds is not None else self._timeout
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(
                    timeout=timeout, transport=self._transport, trust_env=False, follow_redirects=False,
                ) as client:
                    async with client.stream(
                        "POST", self._endpoint, content=body,
                        headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                    ) as response:
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes():
                            if len(response_body) + len(chunk) > _MAX_RESPONSE_BYTES:
                                raise ChatModelError("model_invalid_result")
                            response_body.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise ChatModelError("model_timeout") from None
        except httpx.HTTPError:
            raise ChatModelError("model_unavailable") from None
        return _response_text(response_body)
