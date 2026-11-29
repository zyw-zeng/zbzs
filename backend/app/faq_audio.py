"""Private, bounded audio cache for approved FAQ publications."""

import hashlib
import io
import json
import re
import wave
from dataclasses import asdict, dataclass, field

from sqlalchemy import CheckConstraint, ForeignKey, LargeBinary, String, and_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .adapters.minimax import AUDIO_CHANNELS, AudioResult, MAX_FRAMES, SAMPLE_RATE, SAMPLE_WIDTH
from .db import Base, utc_now
from .models import Entitlement, Faq, FaqVersion, Room, RoomGrant, VoiceProfile, WorkspaceSettings, active_room_grant_filter


class FaqAudio(Base):
    __tablename__ = "faq_audio"
    __table_args__ = (CheckConstraint("duration_ms BETWEEN 1 AND 12000", name="ck_faq_audio_duration"),)

    faq_id: Mapped[str] = mapped_column(ForeignKey("faqs.id", ondelete="CASCADE"), primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(64))
    wav: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_ms: Mapped[int]


@dataclass(frozen=True, slots=True)
class FaqAudioKey:
    faq_id: str
    workspace_id: str
    revision: int
    publication_epoch: int
    voice_profile_id: str
    provider_voice_id: str = field(repr=False)
    text: str = field(repr=False)


def _cache_key(key: FaqAudioKey, profile: str) -> str | None:
    if not isinstance(profile, str) or not re.fullmatch(r"[0-9a-f]{64}", profile):
        return None
    payload = json.dumps([profile, asdict(key)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _eligible_faq(key: FaqAudioKey, *columns):
    now = utc_now()
    return select(*columns).select_from(Faq).join(FaqVersion, and_(
        FaqVersion.faq_id == Faq.id, FaqVersion.revision == Faq.published_revision,
        FaqVersion.workspace_id == Faq.workspace_id, FaqVersion.room_id == Faq.room_id,
    )).join(Room, and_(Room.id == Faq.room_id, Room.workspace_id == Faq.workspace_id)).join(RoomGrant, and_(
        RoomGrant.workspace_id == Room.workspace_id, RoomGrant.platform == Room.platform, RoomGrant.room_key == Room.room_key,
    )).join(Entitlement, Entitlement.workspace_id == Faq.workspace_id).join(
        WorkspaceSettings, WorkspaceSettings.workspace_id == Faq.workspace_id,
    ).join(VoiceProfile, and_(VoiceProfile.id == WorkspaceSettings.voice_profile_id,
                              VoiceProfile.workspace_id == Faq.workspace_id)).where(
        Faq.id == key.faq_id, Faq.workspace_id == key.workspace_id, Faq.published_revision == key.revision,
        Faq.publication_epoch == key.publication_epoch, Faq.published_at.is_not(None),
        active_room_grant_filter(now), RoomGrant.allow_playback.is_(True), Room.platform == "douyin",
        Entitlement.disabled_at.is_(None), Entitlement.valid_until > now,
        VoiceProfile.id == key.voice_profile_id, VoiceProfile.provider_voice_id == key.provider_voice_id,
        VoiceProfile.enabled.is_(True),
    )


def _valid_audio(audio: AudioResult) -> bool:
    frame_width = SAMPLE_WIDTH * AUDIO_CHANNELS
    if not isinstance(audio, AudioResult) or type(audio.wav) is not bytes or not 44 < len(audio.wav) <= 44 + MAX_FRAMES * frame_width:
        return False
    if type(audio.duration_ms) is not int:
        return False
    try:
        with wave.open(io.BytesIO(audio.wav), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, "NONE"):
                return False
            frames = wav.getnframes()
            byte_count = frames * frame_width
            return (0 < frames <= MAX_FRAMES and len(audio.wav) == 44 + byte_count
                    and audio.duration_ms == (frames * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
                    and len(wav.readframes(frames)) == byte_count)
    except (EOFError, OSError, wave.Error):
        return False


def read_faq_audio(db: Session, key: FaqAudioKey, profile: str) -> AudioResult | None:
    fingerprint = _cache_key(key, profile)
    if fingerprint is None:
        return None
    cached = db.execute(_eligible_faq(key, FaqVersion.answer, FaqAudio.wav, FaqAudio.duration_ms, FaqAudio.sha256)
                        .join(FaqAudio, FaqAudio.faq_id == Faq.id).where(FaqAudio.cache_key == fingerprint)).one_or_none()
    if cached is None or cached.answer != key.text:
        return None
    audio = AudioResult(cached.wav, cached.duration_ms)
    if not _valid_audio(audio) or hashlib.sha256(audio.wav).hexdigest() != cached.sha256:
        return None
    return audio


def store_faq_audio(db: Session, key: FaqAudioKey, profile: str, audio: AudioResult) -> bool:
    fingerprint = _cache_key(key, profile)
    if fingerprint is None or not _valid_audio(audio):
        return False
    # Publication changes and cache replacement serialize on the scoped FAQ parent.
    parent = db.scalar(select(Faq.id).where(Faq.id == key.faq_id, Faq.workspace_id == key.workspace_id).with_for_update())
    if parent is None:
        return False
    approved_answer = db.scalar(_eligible_faq(key, FaqVersion.answer))
    if approved_answer is None or approved_answer != key.text:
        return False

    cached = db.get(FaqAudio, key.faq_id, populate_existing=True)
    if cached is None:
        cached = FaqAudio(faq_id=key.faq_id)
        db.add(cached)
    cached.cache_key = fingerprint
    cached.wav = audio.wav
    cached.sha256 = hashlib.sha256(audio.wav).hexdigest()
    cached.duration_ms = audio.duration_ms
    db.flush()
    return True
