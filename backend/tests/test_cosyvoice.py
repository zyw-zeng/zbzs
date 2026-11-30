import asyncio
import io
import json
import wave

import httpx
import pytest

from app.adapters.cosyvoice import CosyVoiceTTS, TtsError


ENDPOINT = "https://voice.example.test/api/v1/services/audio/tts/SpeechSynthesizer"
RESULT_URL = "https://dashscope-result.example.test/fixture.wav?token=fixture"
TEST_KEY = "fixture-key"
APPROVED_TEXT = "可以折叠收纳。"


def wav_bytes(pcm: bytes, *, sample_rate: int = 24_000, channels: int = 1, width: int = 2) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((channels, width, sample_rate, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)
    return output.getvalue()


def run_synthesis(handler):
    provider = CosyVoiceTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    return asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang"))


def test_converts_provider_wav_url_to_canonical_wav():
    pcm = b"\xe8\x03\x18\xfc" * 240
    source = wav_bytes(pcm)

    def handler(request):
        if request.method == "POST":
            assert str(request.url) == ENDPOINT
            assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
            assert json.loads(request.content) == {
                "model": "cosyvoice-v3-plus",
                "input": {"text": APPROVED_TEXT, "voice": "longanyang", "format": "wav", "sample_rate": 24_000},
            }
            return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": RESULT_URL}}})
        assert request.method == "GET"
        assert str(request.url) == RESULT_URL
        return httpx.Response(200, content=source)

    provider = CosyVoiceTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    result = asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang"))
    assert result.duration_ms == 20
    with wave.open(io.BytesIO(result.wav), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getframerate() == 24_000
        assert audio.readframes(audio.getnframes()) == pcm


def test_from_env_and_model_override(monkeypatch):
    monkeypatch.setenv("ZBZS_COSYVOICE_API_KEY", TEST_KEY)
    monkeypatch.setenv("ZBZS_COSYVOICE_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("ZBZS_COSYVOICE_MODEL", "cosyvoice-v3-flash")

    def handler(request):
        assert json.loads(request.content)["model"] == "cosyvoice-v2"
        return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": RESULT_URL}}})

    source = wav_bytes(b"\x01\x02" * 240)
    transport = httpx.MockTransport(lambda request: (
        httpx.Response(200, content=source) if request.method == "GET" else handler(request)))
    provider = CosyVoiceTTS.from_env(http_transport=transport)
    assert provider.configured
    assert asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang", model="cosyvoice-v2")).duration_ms == 10


def test_upgrades_documented_aliyun_result_url_to_https():
    official_url = "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/fixture.wav?token=fixture"
    source = wav_bytes(b"\x01\x02" * 240)

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": official_url}}})
        assert str(request.url).startswith("https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/")
        return httpx.Response(200, content=source)

    provider = CosyVoiceTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    assert asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang")).duration_ms == 10


@pytest.mark.parametrize("overrides", [
    {"endpoint": "http://voice.example.test/api"},
    {"endpoint": "https:///api"},
    {"endpoint": "https://operator:private-password@voice.example.test/api"},
    {"endpoint": "https://voice.example.test/api#fragment"},
    {"api_key": None},
    {"api_key": "fixture key"},
    {"model": "bad model"},
    {"timeout_seconds": float("nan")},
])
def test_invalid_configuration_never_sends(overrides):
    def forbid_request(_request):
        pytest.fail("invalid CosyVoice configuration tried to send a request")

    options = {"api_key": TEST_KEY, "endpoint": ENDPOINT, "http_transport": httpx.MockTransport(forbid_request), **overrides}
    provider = CosyVoiceTTS(**options)
    assert not provider.configured
    with pytest.raises(TtsError, match="^tts_unconfigured$"):
        asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang"))


@pytest.mark.parametrize("body, code", [
    ({"output": {"finish_reason": "stop", "audio": {"url": "http://insecure.example.test/a.wav"}}}, "tts_invalid_response"),
    ({"output": {"finish_reason": "stop", "audio": {}}}, "tts_invalid_response"),
    ({"output": {"finish_reason": "length", "audio": {"url": RESULT_URL}}}, "tts_invalid_response"),
])
def test_rejects_invalid_provider_result(body, code):
    with pytest.raises(TtsError, match=f"^{code}$"):
        run_synthesis(lambda request: httpx.Response(200, json=body))


def test_rejects_invalid_download_audio():
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": RESULT_URL}}})
        return httpx.Response(200, content=b"not wav")

    provider = CosyVoiceTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    with pytest.raises(TtsError, match="^tts_invalid_audio$"):
        asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang"))


def test_rejects_audio_longer_than_twelve_seconds():
    source = wav_bytes(b"\x01\x02" * (24_000 * 12 + 1))

    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"output": {"finish_reason": "stop", "audio": {"url": RESULT_URL}}})
        return httpx.Response(200, content=source)

    provider = CosyVoiceTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    with pytest.raises(TtsError, match="^tts_audio_too_long$"):
        asyncio.run(provider.synthesize(APPROVED_TEXT, "longanyang"))
