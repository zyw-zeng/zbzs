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


DEFAULT_ENDPOINT = ""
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

    async def synthesize(self, text: str, provider_voice_id: str, model: str | None = None,
                         instruction: str | None = None) -> AudioResult:
        """Synthesize approved text and download the provider's short-lived WAV URL."""
        if (not text.strip() or len(text) >= 10_000 or not provider_voice_id.strip()):
            raise TtsError("tts_invalid_input")
        endpoint = self._configured_endpoint()
        selected_model = self._model if model is None else model.strip()
        if endpoint is None or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", selected_model):
            raise TtsError("tts_unconfigured")

        input_payload = {"text": text, "voice": provider_voice_id, "format": OUTPUT_FORMAT,
                         "sample_rate": SAMPLE_RATE}
        if instruction and instruction.strip():
            input_payload["instruction"] = instruction.strip()
        payload = {
            "model": selected_model,
            "input": input_payload,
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
                            error_body = await response.aread()
                            detail = error_body.decode("utf-8", "ignore")[:500] if error_body else ""
                            raise TtsError("tts_http_error", f"HTTP {response.status_code}: {detail}")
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

    async def list_voices(self) -> list[dict]:
        """CosyVoice v3 系统音色列表（cosyvoice-v3-flash / v3-plus）。

        来源：百炼文档「CosyVoice 音色列表」。v3.5 系列不支持系统音色，
        复刻/设计音色需在百炼控制台开通后使用。
        """
        if self._configured_endpoint() is None:
            raise TtsError("tts_unconfigured")
        voices = [
            ("longanyang", "龙安洋"), ("longanhuan_v3", "龙安欢 V3"), ("longanhuan", "龙安欢"),
            ("longhuhu_v3", "龙呼呼"), ("longpaopao_v3", "龙泡泡"), ("longjielidou_v3", "龙杰力豆"),
            ("longxian_v3", "龙仙"), ("longling_v3", "龙铃"), ("longshanshan_v3", "龙闪闪"),
            ("longniuniu_v3", "龙牛牛"), ("longjiaxin_v3", "龙嘉欣"), ("longjiayi_v3", "龙嘉怡"),
            ("longanyue_v3", "龙安粤"), ("longlaotie_v3", "龙老铁"), ("longshange_v3", "龙陕哥"),
            ("longanmin_v3", "龙安闽"), ("loongkyong_v3", "韩语女声"), ("loongriko_v3", "Riko（日语）"),
            ("loongtomoka_v3", "日语女声"), ("loongabby_v3", "美式英文女"), ("loongandy_v3", "美式英文男"),
            ("loongannie_v3", "美式英文女"), ("loongava_v3", "美式英文女"), ("loongbeth_v3", "美式英文女"),
            ("loongbetty_v3", "美式英文女"), ("loongcally_v3", "美式英文女"), ("loongcindy_v3", "美式英文女"),
            ("loongdavid_v3", "美式英文男"), ("loongdonna_v3", "美式英文女"), ("loongemily_v3", "英式英文女"),
            ("loongeric_v3", "英式英文男"), ("loongluna_v3", "英式英文女"), ("loongluca_v3", "英式英文男"),
            ("loongtomoya_v3", "日语男声"), ("loongyuuna_v3", "Yuuna（日语）"), ("loongyuuma_v3", "Yuuma（日语）"),
            ("loongjihun_v3", "Jihun（韩语）"), ("loongindah_v3", "印尼女声"), ("longfei_v3", "龙飞"),
            ("longyingxiao_v3", "龙应笑"), ("longyingxun_v3", "龙应询"), ("longyingjing_v3", "龙应静"),
            ("longyingling_v3", "龙应聆"), ("longyingtao_v3", "龙应桃"), ("longxiaochun_v3", "龙小淳"),
            ("longxiaoxia_v3", "龙小夏"), ("longyumi_v3", "YUMI"), ("longanyun_v3", "龙安昀"),
            ("longanwen_v3", "龙安温"), ("longanli_v3", "龙安莉"), ("longanlang_v3", "龙安朗"),
            ("longyingmu_v3", "龙应沐"), ("longantai_v3", "龙安台"), ("longhua_v3", "龙华"),
            ("longcheng_v3", "龙橙"), ("longze_v3", "龙泽"), ("longzhe_v3", "龙哲"),
            ("longyan_v3", "龙颜"), ("longxing_v3", "龙星"), ("longtian_v3", "龙天"),
            ("longwan_v3", "龙婉"), ("longqiang_v3", "龙嫱"), ("longfeifei_v3", "龙菲菲"),
        ]
        return [{"voice_id": voice_id, "name": name} for voice_id, name in voices]


def _audio_url(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise TtsError("tts_invalid_response") from None
    if not isinstance(payload, dict):
        raise TtsError("tts_invalid_response")
    output = payload.get("output")
    if not isinstance(output, dict):
        raise TtsError("tts_invalid_response")
    finish = output.get("finish_reason")
    if finish is not None and finish != "stop":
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
    """解析 PCM WAV。

    兼容 DashScope OSS 返回的流式占位头：``data`` 块大小可能被写成
    ``0x7fffffff``，导致 ``wave`` 模块算出的帧数巨大，这里手动解析并取实际字节。
    """
    data = bytes(body)
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise TtsError("tts_invalid_audio")

    pos = 12
    channels = sampwidth = framerate = 0
    pcm: bytes | None = None
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        if chunk_id == b"fmt ":
            fmt = data[pos + 8:pos + 8 + size]
            if len(fmt) < 16 or int.from_bytes(fmt[0:2], "little") != 1:  # 仅接受 PCM
                raise TtsError("tts_invalid_audio")
            channels = int.from_bytes(fmt[2:4], "little")
            framerate = int.from_bytes(fmt[4:8], "little")
            sampwidth = int.from_bytes(fmt[14:16], "little") // 8
        elif chunk_id == b"data":
            # data 块大小可能是流式占位，直接取到文件末尾的实际字节
            pcm = data[pos + 8:]
            break
        pos += 8 + size
        if pos % 2:
            pos += 1

    if pcm is None or (channels, sampwidth, framerate) != (AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE):
        raise TtsError("tts_invalid_audio")
    frames = len(pcm) // (sampwidth * channels)
    if not 0 < frames <= MAX_FRAMES:
        raise TtsError("tts_audio_too_long" if frames > MAX_FRAMES else "tts_invalid_audio")

    rendered = io.BytesIO()
    with wave.open(rendered, "wb") as output:
        output.setparams((AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        output.writeframes(pcm[:frames * sampwidth * channels])
    duration_ms = (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
    return AudioResult(rendered.getvalue(), duration_ms)
