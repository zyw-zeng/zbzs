import asyncio
import io
import json
import wave

import httpx
import pytest

from app.adapters.minimax import MiniMaxTTS, TtsError


ENDPOINT = "https://voice.example.test/v1/t2a_v2"
TEST_KEY = "fixture-key"
APPROVED_TEXT = "可以折叠收纳。"


def audio_response(pcm: bytes) -> dict:
    return {
        "data": {"audio": pcm.hex(), "status": 2},
        "extra_info": {
            "audio_length": (len(pcm) // 2) * 1000 // 24_000,
            "audio_sample_rate": 24_000,
            "audio_channel": 1,
            "audio_format": "pcm",
            "audio_size": len(pcm),
        },
        "base_resp": {"status_code": 0},
    }


def run_synthesis(handler):
    provider = MiniMaxTTS(TEST_KEY, endpoint=ENDPOINT, http_transport=httpx.MockTransport(handler))
    return asyncio.run(provider.synthesize(APPROVED_TEXT, "test-voice"))


def test_converts_valid_minimax_response_to_pcm_wav(monkeypatch):
    monkeypatch.setenv("ZBZS_MINIMAX_API_KEY", TEST_KEY)
    monkeypatch.setenv("ZBZS_MINIMAX_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("ZBZS_MINIMAX_MODEL", "custom-model")
    pcm = b"\xe8\x03\x18\xfc" * 240

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == ENDPOINT
        assert request.headers["authorization"] == f"Bearer {TEST_KEY}"
        assert json.loads(request.content) == {
            "model": "custom-model", "text": APPROVED_TEXT, "voice_setting": {"voice_id": "test-voice", "speed": 1},
            "output_format": "hex", "stream": False,
            "audio_setting": {"sample_rate": 24_000, "format": "pcm", "channel": 1},
        }
        return httpx.Response(200, json=audio_response(pcm))

    provider = MiniMaxTTS.from_env(http_transport=httpx.MockTransport(handler))
    result = asyncio.run(provider.synthesize(APPROVED_TEXT, "test-voice"))
    assert result.duration_ms == 20
    with wave.open(io.BytesIO(result.wav), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getframerate() == 24_000
        assert audio.readframes(audio.getnframes()) == pcm


@pytest.mark.parametrize("endpoint", [
    "https://voice.example.test:8443/custom/speech?GroupId=fixture-tenant",
    "https://[2001:db8::42]:8443/custom/speech",
    "https://127.0.0.1:8443/custom/speech",
])
def test_preserves_valid_https_provider_overrides(endpoint):
    def respond(request):
        assert str(request.url) == endpoint
        return httpx.Response(200, json=audio_response(b"\x01\x02" * 480))

    provider = MiniMaxTTS(TEST_KEY, endpoint=endpoint, http_transport=httpx.MockTransport(respond))
    assert provider.configured
    assert asyncio.run(provider.synthesize(APPROVED_TEXT, "test-voice")).duration_ms == 20


@pytest.mark.parametrize("overrides", [
    {"endpoint": ""},
    {"endpoint": "http://voice.example.test/api"},
    {"endpoint": "https:///api"},
    {"endpoint": "https://operator:private-password@voice.example.test/api"},
    {"endpoint": "https://@voice.example.test/api"},
    {"endpoint": "https://voice.example.test:0/api"},
    {"endpoint": "https://voice.example.test:65536/api"},
    {"endpoint": "https://bad..example.test/api"},
    {"endpoint": "https://999.0.0.1/api"},
    {"endpoint": "https://voice.example.test/api#"},
    {"api_key": None},
    {"api_key": "fixture key"},
    {"api_key": " fixture-key "},
    {"model": " "},
    {"timeout_seconds": float("nan")},
])
def test_invalid_or_partial_configuration_is_never_reported_ready_and_never_sent(overrides):
    def forbid_request(_request):
        pytest.fail("invalid MiniMax configuration tried to send a request")

    options = {"api_key": TEST_KEY, "endpoint": ENDPOINT, **overrides}
    provider = MiniMaxTTS(**options, http_transport=httpx.MockTransport(forbid_request))
    assert not provider.configured
    with pytest.raises(TtsError, match="^tts_unconfigured$"):
        asyncio.run(provider.synthesize(APPROVED_TEXT, "test-voice"))


def test_keeps_complete_audio_at_twelve_seconds():
    pcm = b"\x01\x02" * (24_000 * 12)
    result = run_synthesis(lambda request: httpx.Response(200, json=audio_response(pcm)))
    assert result.duration_ms == 12_000
    with wave.open(io.BytesIO(result.wav), "rb") as audio:
        assert audio.getnframes() == 288_000
        assert audio.readframes(audio.getnframes()) == pcm


def test_rejects_audio_that_would_cut_off_the_approved_reply():
    pcm = b"\x01\x02" * (24_000 * 12 + 96)
    with pytest.raises(TtsError, match="^tts_audio_too_long$"):
        run_synthesis(lambda request: httpx.Response(200, json=audio_response(pcm)))


@pytest.mark.parametrize("metadata", [{"audio_size": 2}, {"audio_sample_rate": 48_000}, {"audio_length": 250}])
def test_rejects_truncated_or_inconsistent_provider_audio(metadata):
    invalid = audio_response(b"\x01\x02" * 240)
    invalid["extra_info"].update(metadata)
    with pytest.raises(TtsError, match="^tts_invalid_audio$"):
        run_synthesis(lambda request: httpx.Response(200, json=invalid))


@pytest.mark.parametrize("status, body, code", [
    (503, {"error": "private upstream response"}, "tts_http_error"),
    (200, {"base_resp": {"status_code": 1004, "status_msg": "private upstream response"}}, "tts_provider_error"),
])
def test_remote_error_exposes_only_a_stable_code(status, body, code):
    with pytest.raises(TtsError) as error:
        run_synthesis(lambda request: httpx.Response(status, json=body))
    assert error.value.code == str(error.value) == code


def test_transport_timeout_is_sanitized():
    def timed_out(request):
        raise httpx.ReadTimeout("private upstream response", request=request)

    with pytest.raises(TtsError, match="^tts_timeout$"):
        run_synthesis(timed_out)
