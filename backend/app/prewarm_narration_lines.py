"""Prepare audio for narration lines generated from published product facts."""

import hashlib
from dataclasses import dataclass, field

from sqlalchemy import select

from .audio_cache import audio_fingerprint, valid_audio, verified_audio
from .knowledge_models import ProductFact
from .narration_audio import NarrationLineAudio
from .narration_generation import split_segments
from .narration_runtime import MAX_NARRATION_MS
from .models import NarrationLine
from .prewarm_audio import PrewarmCommand, prewarm
from .tts_router import DEFAULT_QWEN_INSTRUCTION, QWEN_TTS


@dataclass(frozen=True, slots=True)
class NarrationLineAudioKey:
    line_id: str
    workspace_id: str
    text: str = field(repr=False)
    voice_profile_id: str
    provider_voice_id: str = field(repr=False)
    voice_revision: int = 1
    provider: str = "minimax"
    model: str | None = None
    emotion: str | None = None
    tts_instruction: str | None = None
    segment_index: int = 0


def published_line_keys(db, workspace_id, room_id, voice, *, target=None):
    rows = db.execute(select(NarrationLine.id, NarrationLine.text, NarrationLine.emotion, NarrationLine.emotion_segments).join(
        ProductFact, ProductFact.id == NarrationLine.fact_id,
    ).where(NarrationLine.workspace_id == workspace_id, ProductFact.room_id == room_id,
            ProductFact.published_revision.is_not(None), NarrationLine.enabled.is_(True))).all()
    if target is not None and target.line_id not in {row.id for row in rows}:
        return
    for line_id, text, emotion, emotion_segments in rows:
        if target is not None and line_id != target.line_id:
            continue
        for seg_index, seg_text in enumerate(split_segments(text)):
            if target is not None and seg_index != target.segment_index:
                continue
            segment_emotion = emotion
            if isinstance(emotion_segments, list) and seg_index < len(emotion_segments):
                item = emotion_segments[seg_index]
                if isinstance(item, dict):
                    segment_emotion = item.get("emotion")
            instruction = DEFAULT_QWEN_INSTRUCTION if voice.provider == QWEN_TTS else None
            yield NarrationLineAudioKey(line_id, workspace_id, seg_text, voice.id, voice.provider_voice_id,
                                        voice.availability_revision, voice.provider, voice.model, segment_emotion,
                                        instruction,
                                        segment_index=seg_index)


def read_line_audio(db, key, profile):
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None:
        return None
    cached = db.get(NarrationLineAudio, (key.line_id, key.segment_index))
    if cached is None or cached.cache_key != fingerprint:
        return None
    return verified_audio(cached.wav, cached.duration_ms, cached.sha256, MAX_NARRATION_MS)


def store_line_audio(db, key, profile, audio):
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None or not valid_audio(audio, MAX_NARRATION_MS):
        return False
    parent = db.get(NarrationLine, key.line_id)
    if parent is None or not parent.enabled:
        return False
    segments = split_segments(parent.text)
    if key.segment_index >= len(segments) or segments[key.segment_index] != key.text:
        return False
    cached = db.get(NarrationLineAudio, (key.line_id, key.segment_index), populate_existing=True)
    if cached is None:
        cached = NarrationLineAudio(line_id=key.line_id, segment_index=key.segment_index)
        db.add(cached)
    cached.cache_key = fingerprint
    cached.wav = audio.wav
    cached.sha256 = hashlib.sha256(audio.wav).hexdigest()
    cached.duration_ms = audio.duration_ms
    db.flush()
    return True


COMMAND = PrewarmCommand("prewarm_narration_lines", "为已发布商品预生成讲解话术语音。",
                         published_line_keys, read_line_audio, store_line_audio, max_duration_ms=MAX_NARRATION_MS)


def main(argv=None, *, settings=None, tts=None) -> int:
    return prewarm(COMMAND, argv, settings=settings, tts=tts)


if __name__ == "__main__":
    raise SystemExit(main())
