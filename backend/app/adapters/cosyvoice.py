"""Safe non-streaming CosyVoice HTTP speech synthesis."""

import asyncio
import hashlib
import io
import json
import math
import os
import re
import wave
from ipaddress import ip_address
from urllib.parse import urlsplit, urlunsplit

import httpx

from .minimax import AudioResult, TtsError


DEFAULT_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
COSYVOICE_ENDPOINT_ENV = "ZBZS_COSYVOICE_ENDPOINT"
DEFAULT_MODEL = "cosyvoice-v3-plus"
SAMPLE_RATE = 24_000
SAMPLE_WIDTH = 2
AUDIO_CHANNELS = 1
MAX_FRAMES = SAMPLE_RATE * 12
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
OUTPUT_FORMAT = "wav"
HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def cosyvoice_endpoint(value: str) -> httpx.URL | None:
    """Accept only absolute HTTPS endpoints without private or malformed hosts."""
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


class CosyVoiceTTS:
    def __init__(self, api_key: str | None = None, *, endpoint: str = DEFAULT_ENDPOINT,
                 model: str = DEFAULT_MODEL, timeout_seconds: float = 8.0,
                 http_transport: httpx.AsyncBaseTransport | None = None):
        self._api_key = api_key or ""
        self._endpoint = endpoint
        self._model = model
        self._timeout = timeout_seconds
        self._transport = http_transport

    @classmethod
    def from_env(cls, *, http_transport: httpx.AsyncBaseTransport | None = None) -> "CosyVoiceTTS":
        return cls(
            api_key=os.getenv("ZBZS_COSYVOICE_API_KEY"),
            endpoint=os.getenv(COSYVOICE_ENDPOINT_ENV, DEFAULT_ENDPOINT),
            model=os.getenv("ZBZS_COSYVOICE_MODEL", DEFAULT_MODEL),
            http_transport=http_transport,
        )

    @property
    def configured(self) -> bool:
        return self._configured_endpoint() is not None

    def _configured_endpoint(self) -> httpx.URL | None:
        if (not self._api_key or not self._api_key.isascii() or not self._api_key.isprintable()
                or any(character.isspace() for character in self._api_key)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", self._model.strip())
                or not math.isfinite(self._timeout) or self._timeout <= 0):
            return None
        return cosyvoice_endpoint(self._endpoint)

    @property
    def cache_profile(self) -> str:
        try:
            endpoint = str(httpx.URL(self._endpoint).copy_with(username=None, password=None, fragment=None))
        except (httpx.InvalidURL, TypeError):
            endpoint = ""
        profile = ["aliyun_cosyvoice", endpoint, self._model, OUTPUT_FORMAT, SAMPLE_RATE,
                   SAMPLE_WIDTH, AUDIO_CHANNELS, MAX_FRAMES]
        return hashlib.sha256(json.dumps(profile, separators=(",", ":")).encode("utf-8")).hexdigest()

    async def synthesize(self, text: str, provider_voice_id: str, model: str | None = None) -> AudioResult:
        """Synthesize approved text and download the provider's short-lived WAV URL."""
        if (not text.strip() or len(text) >= 10_000 or not provider_voice_id.strip()):
            raise TtsError("tts_invalid_input")
        endpoint = self._configured_endpoint()
        selected_model = self._model if model is None else model.strip()
        if endpoint is None or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", selected_model):
            raise TtsError("tts_unconfigured")

        payload = {
            "model": selected_model,
            "input": {"text": text, "voice": provider_voice_id, "format": OUTPUT_FORMAT,
                       "sample_rate": SAMPLE_RATE},
        }
        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                             follow_redirects=False, trust_env=False) as client:
                    async with client.stream("POST", endpoint, json=payload, headers={
                            "Authorization": f"Bearer {self._api_key}",
                            "Accept": "application/json",
                    }) as response:
                        if not response.is_success:
                            raise TtsError("tts_http_error")
                        response_body = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                            if len(response_body) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise TtsError("tts_response_too_large")
                            response_body.extend(chunk)
                    audio_url = _audio_url(response_body)
                    safe_url = _audio_download_endpoint(audio_url)
                    if safe_url is None:
                        raise TtsError("tts_invalid_response")
                    async with client.stream("GET", safe_url, headers={"Accept": "audio/wav"}) as download:
                        if not download.is_success:
                            raise TtsError("tts_http_error")
                        result = bytearray()
                        async for chunk in download.aiter_bytes(chunk_size=64 * 1024):
                            if len(result) + len(chunk) > MAX_RESPONSE_BYTES:
                                raise TtsError("tts_response_too_large")
                            result.extend(chunk)
        except (TimeoutError, httpx.TimeoutException):
            raise TtsError("tts_timeout") from None
        except httpx.HTTPError:
            raise TtsError("tts_transport_error") from None

        return _decode_wav(result)


def _audio_url(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise TtsError("tts_invalid_response") from None
    if not isinstance(payload, dict):
        raise TtsError("tts_invalid_response")
    output = payload.get("output")
    if not isinstance(output, dict) or output.get("finish_reason") != "stop":
        raise TtsError("tts_invalid_response")
    audio = output.get("audio")
    url = audio.get("url") if isinstance(audio, dict) else None
    if not isinstance(url, str) or not url:
        raise TtsError("tts_invalid_response")
    return url


def _audio_download_endpoint(value: str) -> httpx.URL | None:
    """Upgrade CosyVoice's documented OSS HTTP URL before validating it."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if (parts.scheme == "http" and parts.hostname
            and parts.hostname.lower().endswith(".aliyuncs.com")):
        value = urlunsplit(("https", parts.netloc, parts.path, parts.query, parts.fragment))
    return cosyvoice_endpoint(value)


def _decode_wav(body: bytearray) -> AudioResult:
    try:
        source = io.BytesIO(body)
        with wave.open(source, "rb") as input_wav:
            if (input_wav.getnchannels(), input_wav.getsampwidth(), input_wav.getframerate(),
                    input_wav.getcomptype()) != (AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, "NONE"):
                raise TtsError("tts_invalid_audio")
            frames = input_wav.getnframes()
            if not 0 < frames <= MAX_FRAMES:
                raise TtsError("tts_audio_too_long" if frames > MAX_FRAMES else "tts_invalid_audio")
            pcm = input_wav.readframes(frames)
            if len(pcm) != frames * SAMPLE_WIDTH * AUDIO_CHANNELS:
                raise TtsError("tts_invalid_audio")
    except TtsError:
        raise
    except (EOFError, OSError, wave.Error):
        raise TtsError("tts_invalid_audio") from None

    rendered = io.BytesIO()
    with wave.open(rendered, "wb") as output:
        output.setparams((AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    duration_ms = (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
    return AudioResult(rendered.getvalue(), duration_ms)
