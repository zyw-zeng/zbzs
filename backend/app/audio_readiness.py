"""Room-level readiness of the current private audio cache entries."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, case, select
from sqlalchemy.orm import Session

from .audio_cache import audio_fingerprint
from .audio_preparation import BATCH_LIMIT, FIXTURE_PROFILE, preparation_fixture
from .contracts import ApiError, success
from .db import get_read_snapshot, iso, utc_now
from .faq_audio import FaqAudio, FaqAudioKey
from .models import Faq, FaqVersion, Room, RoomGrant, VoicePool, VoiceProfile, WorkspaceSettings, active_room_grant_filter
from .narration_audio import MAX_LINE_POSITION, NarrationAudio, NarrationAudioKey
from .narration_models import NarrationScript, NarrationVersion
from .narration_runtime import publication_key
from .security import get_principal, require_merchant
from .tts_router import SUPPORTED_PROVIDERS, TTSRouter


router = APIRouter()


def faq_readiness(db: Session, room: Room, voice: VoiceProfile, profile: str) -> dict[str, int]:
    query = (
        select(Faq.id, FaqVersion.revision, Faq.publication_epoch, FaqAudio.cache_key,
               case((FaqAudio.cache_key.is_not(None), FaqVersion.answer)).label("answer"))
        .select_from(Faq)
        .join(FaqVersion, and_(
            FaqVersion.faq_id == Faq.id, FaqVersion.revision == Faq.published_revision,
            FaqVersion.workspace_id == Faq.workspace_id, FaqVersion.room_id == Faq.room_id,
        ))
        .outerjoin(FaqAudio, FaqAudio.faq_id == Faq.id)
        .where(Faq.workspace_id == room.workspace_id, Faq.room_id == room.id, Faq.published_at.is_not(None))
    )
    published = prepared = 0
    with db.execute(query.execution_options(yield_per=100)) as rows:
        for row in rows:
            published += 1
            if row.cache_key is not None:
                expected = FaqAudioKey(row.id, room.workspace_id, row.revision, row.publication_epoch,
                                       voice.id, voice.provider_voice_id, row.answer, voice.availability_revision,
                                       voice.provider, voice.model)
                prepared += row.cache_key == audio_fingerprint(expected, profile)
    return {"published": published, "prepared": prepared}


def narration_readiness(db: Session, room: Room, voice: VoiceProfile, profile: str) -> dict[str, int]:
    query = (
        select(NarrationVersion, NarrationScript.published_at, NarrationAudio.position, NarrationAudio.cache_key)
        .select_from(NarrationScript)
        .join(NarrationVersion, and_(
            NarrationVersion.script_id == NarrationScript.id,
            NarrationVersion.revision == NarrationScript.published_revision,
            NarrationVersion.workspace_id == NarrationScript.workspace_id,
            NarrationVersion.room_id == NarrationScript.room_id,
        ))
        .outerjoin(NarrationAudio, NarrationAudio.script_id == NarrationScript.id)
        .where(NarrationScript.workspace_id == room.workspace_id, NarrationScript.room_id == room.id,
               NarrationScript.published_at.is_not(None))
    )
    rows = db.execute(query).all()
    if not rows:
        return {"published": 0, "prepared": 0}
    version, published_at, _, _ = rows[0]
    published = len(version.lines)
    publication = publication_key((version, published_at))
    prepared = 0
    for _, _, position, fingerprint in rows:
        if position is not None and 0 <= position <= MAX_LINE_POSITION and position < published:
            expected = NarrationAudioKey(version.script_id, room.workspace_id, publication, position,
                                         voice.id, voice.provider_voice_id, version.lines[position],
                                         voice.availability_revision, voice.provider, voice.model)
            prepared += fingerprint == audio_fingerprint(expected, profile)
    return {"published": published, "prepared": prepared}


@router.get("/rooms/{room_id}/audio-readiness")
def room_audio_readiness(room_id: str, request: Request, db: Session = Depends(get_read_snapshot)):
    now = utc_now()
    principal = require_merchant(get_principal(request, db))
    query = (
        select(Room, RoomGrant.allow_playback, VoiceProfile, WorkspaceSettings.revision, WorkspaceSettings.voice_profile_id)
        .select_from(Room)
        .outerjoin(RoomGrant, and_(
            RoomGrant.workspace_id == Room.workspace_id, RoomGrant.platform == Room.platform,
            RoomGrant.room_key == Room.room_key, Room.platform == "douyin", active_room_grant_filter(now),
        ))
        .outerjoin(WorkspaceSettings, WorkspaceSettings.workspace_id == Room.workspace_id)
        .outerjoin(VoiceProfile, and_(
            VoiceProfile.id == WorkspaceSettings.voice_profile_id, VoiceProfile.workspace_id == Room.workspace_id,
            VoiceProfile.enabled.is_(True),
        ))
        .where(Room.id == room_id, Room.workspace_id == principal.workspace_id)
    )
    scope = db.execute(query).one_or_none()
    if scope is None:
        raise ApiError(404, "resource_not_found", "资源不存在")
    room, playback_allowed, voice, settings_revision, voice_profile_id = scope
    result = {"room_id": room.id, "as_of": iso(now), "status": "playback_not_authorized", "voice_label": None,
              "voice_provider": None, "voice_model": None,
              "faq": {"published": 0, "prepared": 0}, "narration": {"published": 0, "prepared": 0},
              "preparation": None}
    if voice is None and voice_profile_id:
        voice = db.get(VoicePool, voice_profile_id)
    if playback_allowed:
        result["status"] = "voice_unavailable"
        if voice is not None:
            result.update(voice_label=voice.label, voice_provider=voice.provider, voice_model=voice.model)
            speech = TTSRouter.from_env()
            fixture = preparation_fixture(request)
            if voice.provider not in SUPPORTED_PROVIDERS:
                result["status"] = "voice_provider_unavailable"
                result["preparation"] = {"status": "voice_provider_unavailable", "batch_limit": BATCH_LIMIT,
                                         "settings_revision": settings_revision}
                return success(request, result, headers={"Cache-Control": "private, no-store"})
            profile = FIXTURE_PROFILE if fixture else speech.cache_profile
            result.update(status="available", faq=faq_readiness(db, room, voice, profile),
                          narration=narration_readiness(db, room, voice, profile))
            result["preparation"] = {"status": "available" if fixture or speech.provider_configured(voice.provider)
                                     else "tts_unconfigured",
                                     "batch_limit": BATCH_LIMIT, "settings_revision": settings_revision}
    return success(request, result, headers={"Cache-Control": "private, no-store"})
