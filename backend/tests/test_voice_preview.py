import asyncio
import base64
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest

from app.adapters.cosyvoice import CosyVoiceTTS
from app.adapters.minimax import AudioResult, MiniMaxTTS
from app.adapters.qwen_tts import QwenTTS
from app.tts_router import TTSRouter
from app.db import utc_now
from app.provision import main as provision
from app.voice_preview import VoicePreview
from test_audio_readiness import open_room
from test_operations import admin_token
from test_runtime import data, send
from test_worker import real_source_client, sample_audio


PREVIEW_TEXT = "你好，这是一段直播助手音色试听。"


def fake_router(speech):
    return TTSRouter(speech, CosyVoiceTTS(), QwenTTS())


def voice_id(client, token):
    return data(send(client, "GET", "/voice-profiles", token))["items"][0]["id"]


def preview_path(voice):
    return f"/voice-profiles/{voice}/preview"


def error(response, code, name):
    assert response.status_code == code, response.text
    assert response.json()["error"]["code"] == name


def preview(response, voice, source):
    item = data(response)
    assert set(item) == {"voice_profile_id", "format", "source", "duration_ms", "sha256", "wav_base64"}
    assert item["voice_profile_id"] == voice and item["format"] == "audio/wav" and item["source"] == source
    assert 0 < item["duration_ms"] <= 6000
    assert {"private", "no-store"} <= {part.strip() for part in response.headers["Cache-Control"].split(",")}
    pcm = base64.b64decode(item["wav_base64"], validate=True)
    assert pcm.startswith(b"RIFF") and hashlib.sha256(pcm).hexdigest() == item["sha256"]
    return pcm


class LocalSpeech:
    configured = True
    cache_profile = "7" * 64

    def __init__(self):
        self.calls = []

    async def synthesize(self, text, voice):
        self.calls.append((text, voice))
        return sample_audio()


def test_voice_preview_uses_fixed_phrase_scopes_voice_and_reuses_wav_across_clients(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, web, android, _ = open_room(client, admin, "preview-owner")
    _, other, _, _ = open_room(client, admin, "preview-other")
    provider = LocalSpeech()
    monkeypatch.setattr(TTSRouter, "from_env", classmethod(lambda cls: fake_router(provider)))
    voice = voice_id(client, web)
    path = preview_path(voice)
    before = data(send(client, "GET", "/settings", web))
    assert before["voice_profile_id"] == voice
    assert send(client, "POST", path).status_code == 401
    assert send(client, "POST", path, admin).status_code == 403
    error(send(client, "POST", path, other), 404, "voice_profile_not_found")
    assert send(client, "POST", path, web, {"text": "不可接受的自定义输入"}).status_code == 422
    assert provider.calls == []

    first = preview(send(client, "POST", path, web, {}), voice, "provider")
    second = preview(send(client, "POST", path, android), voice, "provider")
    assert first == second == sample_audio().wav
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")]
    assert data(send(client, "GET", "/settings", android)) == before
    other_voice = voice_id(client, other)
    preview(send(client, "POST", preview_path(other_voice), other), other_voice, "provider")
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")] * 2

    assert provision(["voice", "--actor", "platform-admin", "--workspace", "preview-owner",
                      "--provider-voice-id", "second-local-voice", "--label", "另一音色"],
                     settings=client.app.state.settings) == 0
    second_voice = next(item["id"] for item in data(send(client, "GET", "/voice-profiles", web))["items"] if item["id"] != voice)
    error(send(client, "POST", preview_path(second_voice), web), 429, "voice_preview_cooldown")
    provider.cache_profile = "9" * 64
    error(send(client, "POST", path, web), 429, "voice_preview_cooldown")
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")] * 2


@pytest.mark.parametrize("restore_during_request", [False, True])
def test_voice_preview_does_not_deliver_stale_synthesis(real_source_client, monkeypatch, restore_during_request):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, _ = open_room(client, admin, "preview-concurrent")
    voice = voice_id(client, web)
    path = preview_path(voice)
    entered, complete = Event(), Event()

    class HeldSpeech(LocalSpeech):
        async def synthesize(self, text, voice):
            self.calls.append((text, voice))
            entered.set()
            assert await asyncio.to_thread(complete.wait, 7)
            return sample_audio()

    provider = HeldSpeech()
    monkeypatch.setattr(TTSRouter, "from_env", classmethod(lambda cls: fake_router(provider)))
    sessions = client.app.state.session_factory
    listing = f"/admin/users/{owner['id']}/voice-profiles"
    current, = data(send(client, "GET", listing, admin))["items"]

    def availability(row, enabled):
        return data(send(client, "PATCH", f"{listing}/{voice}", admin,
                         {"enabled": enabled, "reason": "联调测试音色许可变更"}, etag=row["etag"]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send, client, "POST", path, web)
        try:
            assert entered.wait(4)
            repeated = pool.submit(send, client, "POST", path, android)
            error(repeated.result(timeout=4), 429, "voice_preview_cooldown")
            disabled = availability(current, False)
            if restore_during_request:
                availability(disabled, True)
        finally:
            complete.set()
        error(first.result(timeout=4), 404, "voice_profile_not_found")
    if not restore_during_request:
        availability(disabled, True)
    with sessions.begin() as db:
        record = db.get(VoicePreview, voice)
        assert record.cache_key is None and record.wav is None
    error(send(client, "POST", path, web), 429, "voice_preview_cooldown")
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")]
    with sessions.begin() as db:
        db.get(VoicePreview, voice).attempted_at = utc_now() - timedelta(seconds=16)
    preview(send(client, "POST", path, web), voice, "provider")
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")] * 2


def test_voice_preview_distinguishes_local_tone_and_rejects_bad_provider_audio(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, web, _, _ = open_room(client, admin, "preview-bad-audio")
    voice = voice_id(client, web)
    path = preview_path(voice)

    class InvalidSpeech(LocalSpeech):
        configured = False

        async def synthesize(self, text, voice):
            self.calls.append((text, voice))
            return AudioResult(b"not-WAV", 20)

    provider = InvalidSpeech()
    monkeypatch.setattr(TTSRouter, "from_env", classmethod(lambda cls: fake_router(provider)))
    error(send(client, "POST", path, web), 503, "voice_preview_unconfigured")
    assert provider.calls == []
    provider.configured = True
    error(send(client, "POST", path, web), 502, "voice_preview_failed")
    error(send(client, "POST", path, web), 429, "voice_preview_cooldown")
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")]
    monkeypatch.setattr(client.app.state, "runtime_fixture", True)
    tone = preview(send(client, "POST", path, web), voice, "fixture")
    assert tone != sample_audio().wav
    assert provider.calls == [(PREVIEW_TEXT, "female-shaonv")]
