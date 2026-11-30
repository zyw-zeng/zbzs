"""Route approved voice profiles to their configured speech provider."""

import hashlib
import json

from .adapters.cosyvoice import CosyVoiceTTS
from .adapters.minimax import AudioResult, MiniMaxTTS, TtsError


MINIMAX = "minimax"
COSYVOICE = "aliyun_cosyvoice"
SUPPORTED_PROVIDERS = (MINIMAX, COSYVOICE)


class TTSRouter:
    """Keep provider selection at the voice-profile boundary.

    The legacy two-argument ``synthesize`` method remains available for callers
    and test doubles that only know about MiniMax. New callers should use
    ``synthesize_voice`` with the provider and optional model from the profile.
    """

    def __init__(self, minimax: MiniMaxTTS, cosyvoice: CosyVoiceTTS):
        self._providers = {MINIMAX: minimax, COSYVOICE: cosyvoice}

    @classmethod
    def from_env(cls, *, http_transport=None) -> "TTSRouter":
        options = {} if http_transport is None else {"http_transport": http_transport}
        return cls(MiniMaxTTS.from_env(**options), CosyVoiceTTS.from_env(**options))

    @property
    def configured(self) -> bool:
        return any(provider.configured for provider in self._providers.values())

    @property
    def cache_profile(self) -> str:
        if not self._providers[COSYVOICE].configured:
            return self._providers[MINIMAX].cache_profile
        if not self._providers[MINIMAX].configured:
            return self._providers[COSYVOICE].cache_profile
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

    async def synthesize_voice(self, text: str, provider: str, provider_voice_id: str,
                               model: str | None = None) -> AudioResult:
        selected = self._providers.get(provider)
        if selected is None:
            raise TtsError("tts_provider_unavailable")
        if provider == COSYVOICE:
            return await selected.synthesize(text, provider_voice_id, model=model)
        if model:
            return await selected.synthesize(text, provider_voice_id, model=model)
        return await selected.synthesize(text, provider_voice_id)

    async def synthesize(self, text: str, provider_voice_id: str) -> AudioResult:
        """Retain the original MiniMax-only call contract."""
        return await self.synthesize_voice(text, MINIMAX, provider_voice_id)


async def synthesize_voice(tts, text: str, provider: str, provider_voice_id: str,
                           model: str | None = None) -> AudioResult:
    """Call a routed TTS instance while keeping existing fakes compatible."""
    route = getattr(tts, "synthesize_voice", None)
    if route is not None:
        return await route(text, provider, provider_voice_id, model)
    if provider != MINIMAX:
        raise TtsError("tts_provider_unavailable")
    return await tts.synthesize(text, provider_voice_id)
