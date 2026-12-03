import asyncio

from app.adapters.minimax import AudioResult, TtsError
from app.tts_router import TTSRouter, synthesize_voice


class FakeMiniMax:
    configured = True
    cache_profile = "a" * 64

    def __init__(self):
        self.calls = []

    async def synthesize(self, text, voice_id):
        self.calls.append((text, voice_id))
        return AudioResult(b"minimax", 1)


class FakeCosyVoice:
    configured = True
    cache_profile = "b" * 64

    def __init__(self):
        self.calls = []

    async def synthesize(self, text, voice_id, model=None):
        self.calls.append((text, voice_id, model))
        return AudioResult(b"cosyvoice", 1)


class FakeQwen:
    configured = True
    cache_profile = "c" * 64

    def __init__(self):
        self.calls = []

    async def synthesize(self, text, voice_id, model=None):
        self.calls.append((text, voice_id, model))
        return AudioResult(b"qwen", 1)


def test_router_selects_profile_provider_and_model():
    minimax, cosyvoice = FakeMiniMax(), FakeCosyVoice()
    router = TTSRouter(minimax, cosyvoice, FakeQwen())

    assert asyncio.run(router.synthesize_voice("你好", "minimax", "female")) == AudioResult(b"minimax", 1)
    assert asyncio.run(router.synthesize_voice("你好", "aliyun_cosyvoice", "long", "cosyvoice-v3")) == AudioResult(b"cosyvoice", 1)
    assert minimax.calls == [("你好", "female")]
    assert cosyvoice.calls == [("你好", "long", "cosyvoice-v3")]


def test_legacy_two_argument_fake_remains_supported():
    fake = FakeMiniMax()
    assert asyncio.run(synthesize_voice(fake, "你好", "minimax", "female")) == AudioResult(b"minimax", 1)


def test_unknown_provider_is_rejected():
    router = TTSRouter(FakeMiniMax(), FakeCosyVoice(), FakeQwen())
    try:
        asyncio.run(router.synthesize_voice("你好", "unknown", "voice"))
    except TtsError as error:
        assert error.code == "tts_provider_unavailable"
    else:
        raise AssertionError("unknown provider must be rejected")
