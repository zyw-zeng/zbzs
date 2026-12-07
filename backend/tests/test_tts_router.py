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

    async def synthesize(self, text, voice_id, model=None, instruction=None):
        self.calls.append((text, voice_id, model, instruction))
        return AudioResult(b"qwen", 1)


def test_router_selects_profile_provider_and_model():
    minimax, cosyvoice = FakeMiniMax(), FakeCosyVoice()
    router = TTSRouter(minimax, cosyvoice, FakeQwen())

    assert asyncio.run(router.synthesize_voice("你好", "minimax", "female")) == AudioResult(b"minimax", 1)
    assert asyncio.run(router.synthesize_voice("你好", "aliyun_cosyvoice", "long", "cosyvoice-v3")) == AudioResult(b"cosyvoice", 1)
    assert minimax.calls == [("你好", "female")]
    assert cosyvoice.calls == [("你好", "long", "cosyvoice-v3")]


def test_qwen_emotion_is_rendered_as_tag_and_instruction():
    router = TTSRouter(FakeMiniMax(), FakeCosyVoice(), FakeQwen())
    assert asyncio.run(router.synthesize_voice("商品卖点", "qwen_tts", "long",
                                               "qwen-audio-3.1-tts-flash", "excited")) == AudioResult(b"qwen", 1)
    assert router._providers["qwen_tts"].calls == [
        ("[excited]商品卖点", "long", "qwen-audio-3.1-tts-flash",
         "你是一名有经验的电商直播主播，像真人一样连续讲解。整体热情、自然、有感染力，重点卖点加强语气和重音，普通说明保持自然。逗号处短暂停顿，句号、问句和感叹句处自然停顿，段落之间稍长停顿。不要机械连读，不要每句话使用相同音高。开场亲切有活力，讲解清晰，回应疑虑时真诚，购买引导自然。语速适中，重点部分可以稍快，数字和规格要清楚，不要持续亢奋，也不要像客服或新闻播报。")
    ]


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
