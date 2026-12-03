import asyncio
import binascii
import hashlib
import io
import json
import math
import os
import re
import wave
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlsplit

import httpx


DEFAULT_ENDPOINT = "https://api.minimax.cn/v1/t2a_v2"
MINIMAX_ENDPOINT_ENV = "ZBZS_MINIMAX_ENDPOINT"
DEFAULT_MODEL = "speech-2.8-turbo"
SAMPLE_RATE = 24_000
SAMPLE_WIDTH = 2
MAX_FRAMES = SAMPLE_RATE * 12
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
AUDIO_CHANNELS = 1
VOICE_SPEED = 1
PROVIDER_AUDIO_FORMAT = "pcm"
PROVIDER_OUTPUT_FORMAT = "hex"
WAV_RENDERER = "wave/pcm-v1"
HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


@dataclass(frozen=True, slots=True)
class AudioResult:
    wav: bytes
    duration_ms: int


class TtsError(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(code)


def minimax_endpoint(value: str) -> httpx.URL | None:
    if re.search(r"[\s\\#\x00-\x1f\x7f]", value):
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.port == 0 or parts.netloc.endswith(":")):
            return None
        endpoint = httpx.URL(value)
    except (ValueError, httpx.InvalidURL):
        return None

    host = endpoint.raw_host.decode("ascii").removesuffix(".")
    try:
        ip_address(host)
    except ValueError:
        if "." in host and re.fullmatch(r"[0-9.]+", host):
            return None
        if len(host) > 253 or not all(HOST_LABEL.fullmatch(label) for label in host.split(".")):
            return None
    return endpoint


class MiniMaxTTS:
    def __init__(self, api_key: str | None = None, *, endpoint: str = DEFAULT_ENDPOINT,
                 model: str = DEFAULT_MODEL, timeout_seconds: float = 8.0,
                 http_transport: httpx.AsyncBaseTransport | None = None):
        self._api_key = api_key or ""
        self._endpoint = endpoint
        self._model = model
        self._timeout = timeout_seconds
        self._transport = http_transport

    @classmethod
    def from_env(cls, *, http_transport: httpx.AsyncBaseTransport | None = None) -> "MiniMaxTTS":
        return cls(
            api_key=os.getenv("ZBZS_MINIMAX_API_KEY"),
            endpoint=os.getenv(MINIMAX_ENDPOINT_ENV, DEFAULT_ENDPOINT),
            model=os.getenv("ZBZS_MINIMAX_MODEL", DEFAULT_MODEL),
            http_transport=http_transport,
        )

    def reconfigure(self, api_key: str | None = None, endpoint: str | None = None, model: str | None = None) -> None:
        """就地更新 Key / 端点 / 模型，供管理端随时更换配置。"""
        if api_key is not None:
            self._api_key = api_key
        if endpoint is not None:
            self._endpoint = endpoint
        if model is not None:
            self._model = model

    @property
    def configured(self) -> bool:
        return self._configured_endpoint() is not None

    def _configured_endpoint(self) -> httpx.URL | None:
        if (not self._api_key or not self._api_key.isascii() or not self._api_key.isprintable()
                or any(character.isspace() for character in self._api_key)
                or not self._model.strip() or not math.isfinite(self._timeout) or self._timeout <= 0):
            return None
        return minimax_endpoint(self._endpoint)

    @property
    def cache_profile(self) -> str:
        try:
            endpoint = str(httpx.URL(self._endpoint).copy_with(username=None, password=None, fragment=None))
        except (httpx.InvalidURL, TypeError):
            endpoint = ""
        profile = ["minimax", endpoint, self._model, PROVIDER_OUTPUT_FORMAT, False, PROVIDER_AUDIO_FORMAT,
                   WAV_RENDERER, VOICE_SPEED, SAMPLE_RATE, SAMPLE_WIDTH, AUDIO_CHANNELS, MAX_FRAMES]
        return hashlib.sha256(json.dumps(profile, separators=(",", ":")).encode("utf-8")).hexdigest()

    async def synthesize(self, text: str, provider_voice_id: str, model: str | None = None) -> AudioResult:
        """Send only caller-approved speech text and the selected provider voice ID."""
        if (not text.strip() or len(text) >= 10_000 or not provider_voice_id.strip()):
            raise TtsError("tts_invalid_input")
        endpoint = self._configured_endpoint()
        selected_model = self._model if model is None else model.strip()
        if endpoint is None or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", selected_model):
            raise TtsError("tts_unconfigured")
        payload = {
            "model": selected_model,
            "text": text,
            "stream": False,
            "output_format": PROVIDER_OUTPUT_FORMAT,
            "voice_setting": {"voice_id": provider_voice_id, "speed": VOICE_SPEED},
            "audio_setting": {"sample_rate": SAMPLE_RATE, "channel": AUDIO_CHANNELS, "format": PROVIDER_AUDIO_FORMAT},
        }
        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                             follow_redirects=False) as client:
                    async with client.stream("POST", endpoint, json=payload, headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Accept": "application/json",
                    }) as response:
                        if not response.is_success:
                            raise TtsError("tts_http_error")
                        result = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                            if len(result) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise TtsError("tts_response_too_large")
                            result.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise TtsError("tts_timeout") from None
        except httpx.HTTPError:
            raise TtsError("tts_transport_error") from None

        return _decode_audio(result)

    async def list_voices(self) -> list[dict]:
        """获取账号可用的音色（系统 + 复刻 + 生成），供管理端自动拉取。"""
        if self._configured_endpoint() is None:
            raise TtsError("tts_unconfigured")
        url = "https://api.minimax.cn/v1/get_voice"
        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                             trust_env=False) as client:
                    response = await client.post(url, json={"voice_type": "all"}, headers={
                        "Authorization": f"Bearer {self._api_key}", "Accept": "application/json"})
                    if not response.is_success:
                        raise TtsError("tts_http_error")
                    data = response.json()
        except (TimeoutError, httpx.TimeoutException):
            raise TtsError("tts_timeout") from None
        except (httpx.HTTPError, ValueError):
            raise TtsError("tts_transport_error") from None

        voices: list[dict] = []
        if isinstance(data, dict):
            for group in ("system_voice", "voice_cloning", "voice_generation"):
                for item in data.get(group) or []:
                    if isinstance(item, dict) and item.get("voice_id"):
                        voices.append({"voice_id": item["voice_id"],
                                       "name": item.get("voice_name") or item["voice_id"]})
        if not voices:
            raise TtsError("tts_invalid_response")
        return voices


def _decode_audio(body: bytearray) -> AudioResult:
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise TtsError("tts_invalid_response") from None
    if not isinstance(payload, dict):
        raise TtsError("tts_invalid_response")
    status = payload.get("base_resp")
    if not isinstance(status, dict) or type(status.get("status_code")) is not int:
        raise TtsError("tts_invalid_response")
    if status["status_code"] != 0:
        raise TtsError("tts_provider_error")

    data, info = payload.get("data"), payload.get("extra_info")
    if not isinstance(data, dict) or data.get("status") != 2 or not isinstance(info, dict):
        raise TtsError("tts_invalid_response")
    audio = data.get("audio")
    if not isinstance(audio, str) or not audio or len(audio) % (2 * SAMPLE_WIDTH):
        raise TtsError("tts_invalid_audio")
    expected_metadata = {"audio_sample_rate": SAMPLE_RATE, "audio_channel": AUDIO_CHANNELS, "audio_size": len(audio) // 2}
    for key, expected in expected_metadata.items():
        if type(info.get(key)) is not int or info[key] != expected:
            raise TtsError("tts_invalid_audio")
    if info.get("audio_format") != PROVIDER_AUDIO_FORMAT:
        raise TtsError("tts_invalid_audio")
    frames = len(audio) // (2 * SAMPLE_WIDTH)
    duration = info.get("audio_length")
    if type(duration) is not int or duration < 0 or abs(duration * SAMPLE_RATE - frames * 1000) > SAMPLE_RATE:
        raise TtsError("tts_invalid_audio")
    if frames > MAX_FRAMES:
        raise TtsError("tts_audio_too_long")
    try:
        pcm = binascii.unhexlify(audio)
    except (binascii.Error, ValueError):
        raise TtsError("tts_invalid_audio") from None

    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setparams((AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    duration_ms = (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
    return AudioResult(stream.getvalue(), duration_ms)
