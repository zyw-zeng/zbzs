"""Route approved voice profiles to their configured speech provider."""

import hashlib
import json

from sqlalchemy import select

from .adapters.cosyvoice import CosyVoiceTTS
from .adapters.minimax import AudioResult, MiniMaxTTS, TtsError
from .adapters.qwen_tts import QwenTTS
from .db import utc_now
from .models import ProviderConfig


MINIMAX = "minimax"
COSYVOICE = "aliyun_cosyvoice"
QWEN_TTS = "qwen_tts"
SUPPORTED_PROVIDERS = (MINIMAX, COSYVOICE, QWEN_TTS)
QWEN_EMOTIONS = frozenset({"excited", "amazed", "empathetic", "serious", "curious",
                           "laughing", "giggles"})
DEFAULT_QWEN_INSTRUCTION = (
    "你是一名有经验的电商直播主播，像真人一样连续讲解。"
    "整体热情、自然、有感染力，重点卖点加强语气和重音，普通说明保持自然。"
    "逗号处短暂停顿，句号、问句和感叹句处自然停顿，段落之间稍长停顿。"
    "不要机械连读，不要每句话使用相同音高。开场亲切有活力，讲解清晰，回应疑虑时真诚，购买引导自然。"
    "语速适中，重点部分可以稍快，数字和规格要清楚，不要持续亢奋，也不要像客服或新闻播报。"
)


# 管理端可随时更换的供应商配置（数据库覆盖，优先级高于环境变量）。
_overrides: dict[str, dict] = {}


def load_overrides(db) -> None:
    """从数据库加载供应商配置覆盖（启动时调用）。"""
    global _overrides
    _overrides = {
        row.provider: {"api_key": row.api_key, "endpoint": row.endpoint, "model": row.model}
        for row in db.scalars(select(ProviderConfig)) if row.provider in SUPPORTED_PROVIDERS
    }


def save_override(db, provider: str, api_key: str, endpoint: str, model: str | None = None) -> None:
    """保存供应商配置并更新运行中的覆盖（空字段保留原值）。"""
    global _overrides
    row = db.get(ProviderConfig, provider)
    previous = {"api_key": row.api_key if row else "", "endpoint": row.endpoint if row else "",
                "model": row.model if row else ""}
    effective = {"api_key": api_key or previous["api_key"],
                 "endpoint": endpoint or previous["endpoint"],
                 "model": model or previous["model"]}
    if row is None:
        row = ProviderConfig(provider=provider, **effective)
        db.add(row)
    else:
        row.api_key = effective["api_key"]
        row.endpoint = effective["endpoint"]
        row.model = effective["model"]
        row.updated_at = utc_now()
    db.flush()
    _overrides[provider] = effective


def _apply_overrides(tts: "TTSRouter") -> None:
    for provider, cfg in _overrides.items():
        tts.reconfigure(provider, api_key=cfg.get("api_key") or None,
                        endpoint=cfg.get("endpoint") or None, model=cfg.get("model") or None)


class TTSRouter:
    """Keep provider selection at the voice-profile boundary.

    The legacy two-argument ``synthesize`` method remains available for callers
    and test doubles that only know about MiniMax. New callers should use
    ``synthesize_voice`` with the provider and optional model from the profile.
    """

    def __init__(self, minimax: MiniMaxTTS, cosyvoice: CosyVoiceTTS, qwen: QwenTTS):
        self._providers = {MINIMAX: minimax, COSYVOICE: cosyvoice, QWEN_TTS: qwen}

    @classmethod
    def from_env(cls, *, http_transport=None) -> "TTSRouter":
        """构造供应商适配器：环境变量作为兜底，数据库配置优先覆盖。"""
        options = {} if http_transport is None else {"http_transport": http_transport}
        router = cls(MiniMaxTTS.from_env(**options), CosyVoiceTTS.from_env(**options), QwenTTS.from_env(**options))
        _apply_overrides(router)
        return router

    @property
    def configured(self) -> bool:
        return any(provider.configured for provider in self._providers.values())

    @property
    def cache_profile(self) -> str:
        # 保持与旧行为一致：未启用 CosyVoice/Qwen 时直接返回 MiniMax 的 cache_profile。
        if not self._providers[COSYVOICE].configured and not self._providers[QWEN_TTS].configured:
            return self._providers[MINIMAX].cache_profile
        profiles = [self._providers[name].cache_profile if self._providers[name].configured else ""
                    for name in SUPPORTED_PROVIDERS]
        return hashlib.sha256(json.dumps(["tts-router-v1", *profiles], separators=(",", ":")).encode()).hexdigest()

    def cache_profile_for(self, provider: str, model: str | None = None) -> str | None:
        selected = self._providers.get(provider)
        if selected is None or not selected.configured:
            return None
        profile = selected.cache_profile
        if model:
            profile = hashlib.sha256(json.dumps([profile, model], separators=(",", ":")).encode()).hexdigest()
        return profile

    def provider_configured(self, provider: str) -> bool:
        return provider in self._providers and self._providers[provider].configured

    def reconfigure(self, provider: str, api_key: str | None = None,
                    endpoint: str | None = None, model: str | None = None) -> None:
        selected = self._providers.get(provider)
        if selected is None:
            raise KeyError(provider)
        selected.reconfigure(api_key=api_key, endpoint=endpoint, model=model)

    def provider_config(self, provider: str) -> dict:
        selected = self._providers.get(provider)
        if selected is None:
            return {}
        return {"provider": provider, "configured": selected.configured,
                "endpoint": getattr(selected, "_endpoint", ""),
                "model": getattr(selected, "_model", "")}

    def providers(self) -> tuple[str, ...]:
        return SUPPORTED_PROVIDERS

    async def synthesize_voice(self, text: str, provider: str, provider_voice_id: str,
                               model: str | None = None, emotion: str | None = None,
                               instruction: str | None = None) -> AudioResult:
        selected = self._providers.get(provider)
        if selected is None:
            raise TtsError("tts_provider_unavailable")
        if provider == QWEN_TTS:
            valid_emotion = emotion if emotion in QWEN_EMOTIONS else None
            marked_text = f"[{valid_emotion}]{text}" if valid_emotion else text
            return await selected.synthesize(marked_text, provider_voice_id, model=model,
                                             instruction=instruction or DEFAULT_QWEN_INSTRUCTION)
        if provider == COSYVOICE:
            return await selected.synthesize(text, provider_voice_id, model=model)
        if model:
            return await selected.synthesize(text, provider_voice_id, model=model)
        return await selected.synthesize(text, provider_voice_id)

    async def synthesize(self, text: str, provider_voice_id: str) -> AudioResult:
        """Retain the original MiniMax-only call contract."""
        return await self.synthesize_voice(text, MINIMAX, provider_voice_id)

    async def list_voices(self, provider: str) -> list[dict]:
        selected = self._providers.get(provider)
        if selected is None:
            raise TtsError("tts_provider_unavailable")
        return await selected.list_voices()


async def synthesize_voice(tts, text: str, provider: str, provider_voice_id: str,
                           model: str | None = None, emotion: str | None = None,
                           instruction: str | None = None) -> AudioResult:
    """Call a routed TTS instance while keeping existing fakes compatible."""
    route = getattr(tts, "synthesize_voice", None)
    if route is not None:
        try:
            return await route(text, provider, provider_voice_id, model, emotion, instruction)
        except TypeError:
            return await route(text, provider, provider_voice_id, model)
    if provider != MINIMAX:
        raise TtsError("tts_provider_unavailable")
    return await tts.synthesize(text, provider_voice_id)
