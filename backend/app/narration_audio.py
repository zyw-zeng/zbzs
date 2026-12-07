"""Private audio for immutable lines of the currently published narration."""

import hashlib
from dataclasses import dataclass, field

from sqlalchemy import CheckConstraint, ForeignKey, LargeBinary, String, and_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .adapters.minimax import AudioResult
from .audio_cache import audio_fingerprint, valid_audio, verified_audio
from .db import Base, utc_now
from .models import Entitlement, Room, RoomGrant, VoiceProfile, Workspace, WorkspaceSettings, active_room_grant_filter
from .narration_models import NarrationScript, NarrationVersion
from .narration_runtime import MAX_NARRATION_MS, publication_key


MAX_LINE_POSITION = 29


class NarrationAudio(Base):
    __tablename__ = "narration_audio"
    __table_args__ = (
        CheckConstraint(f"duration_ms BETWEEN 1 AND {MAX_NARRATION_MS}", name="ck_narration_audio_duration"),
        CheckConstraint(f"position BETWEEN 0 AND {MAX_LINE_POSITION}", name="ck_narration_audio_position"),
    )

    script_id: Mapped[str] = mapped_column(ForeignKey("narration_scripts.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(64))
    wav: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_ms: Mapped[int]


class NarrationLineAudio(Base):
    """讲解话术行的私有音频缓存（商品资料发布时合成），按自然段切分为多段。"""

    __tablename__ = "narration_line_audio"
    __table_args__ = (
        CheckConstraint(f"duration_ms BETWEEN 1 AND {MAX_NARRATION_MS}", name="ck_narration_line_audio_duration"),
    )

    line_id: Mapped[str] = mapped_column(ForeignKey("narration_lines.id", ondelete="CASCADE"), primary_key=True)
    segment_index: Mapped[int] = mapped_column(primary_key=True, default=0, server_default="0")
    cache_key: Mapped[str] = mapped_column(String(64))
    wav: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_ms: Mapped[int]


@dataclass(frozen=True, slots=True)
class NarrationAudioKey:
    script_id: str
    workspace_id: str
    publication: str
    position: int
    voice_profile_id: str
    provider_voice_id: str = field(repr=False)
    text: str = field(repr=False)
    voice_revision: int = 1
    provider: str = "minimax"
    model: str | None = None
    emotion: str | None = None
    tts_instruction: str | None = None


def eligible_narration(key: NarrationAudioKey, *columns):
    now = utc_now()
    return select(NarrationVersion, NarrationScript.published_at, *columns).select_from(NarrationScript).join(
        NarrationVersion, and_(
            NarrationVersion.script_id == NarrationScript.id, NarrationVersion.revision == NarrationScript.published_revision,
            NarrationVersion.workspace_id == NarrationScript.workspace_id, NarrationVersion.room_id == NarrationScript.room_id,
        ),
    ).join(Room, and_(Room.id == NarrationScript.room_id, Room.workspace_id == NarrationScript.workspace_id)).join(
        RoomGrant, and_(RoomGrant.workspace_id == Room.workspace_id, RoomGrant.platform == Room.platform,
                        RoomGrant.room_key == Room.room_key),
    ).join(Entitlement, Entitlement.workspace_id == NarrationScript.workspace_id).join(
        WorkspaceSettings, WorkspaceSettings.workspace_id == NarrationScript.workspace_id,
    ).join(VoiceProfile, and_(VoiceProfile.id == WorkspaceSettings.voice_profile_id,
                              VoiceProfile.workspace_id == NarrationScript.workspace_id)).where(
        NarrationScript.id == key.script_id, NarrationScript.workspace_id == key.workspace_id,
        NarrationScript.published_at.is_not(None),
        active_room_grant_filter(now), RoomGrant.allow_playback.is_(True), Room.platform == "douyin",
        Entitlement.disabled_at.is_(None), Entitlement.valid_until > now,
        VoiceProfile.id == key.voice_profile_id, VoiceProfile.provider_voice_id == key.provider_voice_id,
        VoiceProfile.enabled.is_(True), VoiceProfile.availability_revision == key.voice_revision,
    )


def matches_line(key: NarrationAudioKey, version: NarrationVersion, published_at) -> bool:
    return (key.publication == publication_key((version, published_at))
            and key.position < len(version.lines) and key.text == version.lines[key.position])


def read_narration_audio(db: Session, key: NarrationAudioKey, profile: str) -> AudioResult | None:
    if type(key.position) is not int or not 0 <= key.position <= MAX_LINE_POSITION:
        return None
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None:
        return None
    cached = db.execute(eligible_narration(key, NarrationAudio.wav, NarrationAudio.duration_ms, NarrationAudio.sha256)
                        .join(NarrationAudio, NarrationAudio.script_id == NarrationScript.id)
                        .where(NarrationAudio.position == key.position, NarrationAudio.cache_key == fingerprint)).one_or_none()
    if cached is None:
        return None
    version, published_at, wav, duration_ms, sha256 = cached
    if not matches_line(key, version, published_at):
        return None
    return verified_audio(wav, duration_ms, sha256, MAX_NARRATION_MS)


def store_narration_audio(db: Session, key: NarrationAudioKey, profile: str, audio: AudioResult) -> bool:
    if type(key.position) is not int or not 0 <= key.position <= MAX_LINE_POSITION:
        return False
    fingerprint = audio_fingerprint(key, profile)
    if fingerprint is None or not valid_audio(audio, MAX_NARRATION_MS):
        return False
    # Room revocation serializes by workspace; publication changes use the scoped script lock.
    db.scalar(select(Workspace.id).where(Workspace.id == key.workspace_id).with_for_update(read=True, key_share=True))
    parent = db.scalar(select(NarrationScript.id).where(NarrationScript.id == key.script_id,
                                                       NarrationScript.workspace_id == key.workspace_id).with_for_update())
    if parent is None:
        return False
    publication = db.execute(eligible_narration(key)).one_or_none()
    if publication is None or not matches_line(key, *publication):
        return False

    cached = db.get(NarrationAudio, (key.script_id, key.position), populate_existing=True)
    if cached is None:
        cached = NarrationAudio(script_id=key.script_id, position=key.position)
        db.add(cached)
    cached.cache_key = fingerprint
    cached.wav = audio.wav
    cached.sha256 = hashlib.sha256(audio.wav).hexdigest()
    cached.duration_ms = audio.duration_ms
    db.flush()
    return True
