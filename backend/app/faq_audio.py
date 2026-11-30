"""Private, bounded audio cache for approved FAQ publications."""

import hashlib
from dataclasses import dataclass, field

from sqlalchemy import CheckConstraint, ForeignKey, LargeBinary, String, and_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .adapters.minimax import AudioResult
from .audio_cache import audio_fingerprint, valid_audio, verified_audio
from .db import Base, utc_now
from .models import Entitlement, Faq, FaqVersion, Room, RoomGrant, VoiceProfile, WorkspaceSettings, active_room_grant_filter


MAX_FAQ_AUDIO_MS = 12000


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
    voice_revision: int = 1
    provider: str = "minimax"
    model: str | None = None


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
        VoiceProfile.enabled.is_(True), VoiceProfile.availability_revision == key.voice_revision,
    )


def read_faq_audio(db: Session, key: FaqAudioKey, profile: str) -> AudioResult | None:
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None:
        return None
    cached = db.execute(_eligible_faq(key, FaqVersion.answer, FaqAudio.wav, FaqAudio.duration_ms, FaqAudio.sha256)
                        .join(FaqAudio, FaqAudio.faq_id == Faq.id).where(FaqAudio.cache_key == fingerprint)).one_or_none()
    if cached is None or cached.answer != key.text:
        return None
    return verified_audio(cached.wav, cached.duration_ms, cached.sha256, MAX_FAQ_AUDIO_MS)


def store_faq_audio(db: Session, key: FaqAudioKey, profile: str, audio: AudioResult) -> bool:
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None or not valid_audio(audio, MAX_FAQ_AUDIO_MS):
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
