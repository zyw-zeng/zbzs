"""Shared identity and PCM validation for private speech cache entries."""

import hashlib
import io
import json
import re
import wave
from dataclasses import asdict

from .adapters.minimax import AUDIO_CHANNELS, MAX_FRAMES, SAMPLE_RATE, SAMPLE_WIDTH, AudioResult


def audio_fingerprint(key, profile: str) -> str | None:
    if not isinstance(profile, str) or not re.fullmatch(r"[0-9a-f]{64}", profile):
        return None
    identity = asdict(key)
    if identity.get("voice_revision") == 1:
        # Existing audio remains usable until this voice changes availability.
        del identity["voice_revision"]
    payload = json.dumps([profile, identity], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def valid_audio(audio: AudioResult, max_duration_ms: int) -> bool:
    max_frames = min(MAX_FRAMES, max_duration_ms * SAMPLE_RATE // 1000)
    frame_width = SAMPLE_WIDTH * AUDIO_CHANNELS
    if (not isinstance(audio, AudioResult) or type(audio.wav) is not bytes
            or not 44 < len(audio.wav) <= 44 + max_frames * frame_width
            or type(audio.duration_ms) is not int):
        return False
    try:
        with wave.open(io.BytesIO(audio.wav), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (
                AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, "NONE",
            ):
                return False
            frames = wav.getnframes()
            byte_count = frames * frame_width
            return (0 < frames <= max_frames and len(audio.wav) == 44 + byte_count
                    and audio.duration_ms == (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
                    and len(wav.readframes(frames)) == byte_count)
    except (EOFError, OSError, wave.Error):
        return False


def verified_audio(wav: bytes, duration_ms: int, sha256: str, max_duration_ms: int) -> AudioResult | None:
    audio = AudioResult(wav, duration_ms)
    if valid_audio(audio, max_duration_ms) and hashlib.sha256(wav).hexdigest() == sha256:
        return audio
    return None
