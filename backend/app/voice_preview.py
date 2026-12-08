"""Private, fixed-phrase auditions of enabled merchant voice profiles."""

import base64
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from fastapi import APIRouter, Request
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, LargeBinary, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from starlette.concurrency import run_in_threadpool

from .adapters.minimax import AudioResult, TtsError
from .audio_cache import audio_fingerprint, valid_audio, verified_audio
from .contracts import ApiError, success
from .db import Base, as_utc, new_id, reserve_sqlite_writer, utc_now
from .models import User, VoicePool, VoiceProfile, Workspace, WorkspaceVoiceAssignment
from .provider_usage import reserve_provider_call
from .runtime import fixture_audio
from .security import get_principal, require_merchant
from .tts_router import TTSRouter, synthesize_voice


router = APIRouter()
PREVIEW_TEXT = "你好，这是一段直播助手音色试听。"
MAX_PREVIEW_MS = 6000
PREVIEW_COOLDOWN = timedelta(seconds=15)


class VoicePreview(Base):
    __tablename__ = "voice_previews"
    __table_args__ = (
        CheckConstraint(f"duration_ms BETWEEN 1 AND {MAX_PREVIEW_MS}", name="ck_voice_preview_duration"),
    )

    voice_profile_id: Mapped[str] = mapped_column(ForeignKey("voice_profiles.id", ondelete="CASCADE"), primary_key=True)
    attempt_id: Mapped[str] = mapped_column(String(36))
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cache_key: Mapped[str | None] = mapped_column(String(64))
    wav: Mapped[bytes | None] = mapped_column(LargeBinary)
    sha256: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int | None]


@dataclass(frozen=True, slots=True)
class PreviewAudioKey:
    workspace_id: str
    voice_profile_id: str
    provider_voice_id: str
    text: str = PREVIEW_TEXT
    voice_revision: int = 1
    provider: str = "minimax"
    model: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewAttempt:
    key: PreviewAudioKey
    attempt_id: str
    cache_key: str
    provider: TTSRouter


@dataclass(frozen=True, slots=True)
class ScopedVoice:
    id: str
    workspace_id: str
    provider_voice_id: str
    provider: str
    model: str | None
    availability_revision: int


def scoped_voice(db: Session, request: Request, voice_id: str, *, lock_scope: bool) -> ScopedVoice:
    actor = require_merchant(get_principal(request, db))
    if lock_scope:
        # Account and operator updates use user-before-workspace lock ordering.
        db.scalar(select(User.id).where(User.id == actor.user_id).with_for_update(read=True, key_share=True))
        db.scalar(select(Workspace.id).where(Workspace.id == actor.workspace_id).with_for_update())
        db.expire_all()
        actor = require_merchant(get_principal(request, db))
    workspace_id = actor.workspace_id
    profile = db.scalar(select(VoiceProfile).where(VoiceProfile.id == voice_id, VoiceProfile.workspace_id == workspace_id,
                                                   VoiceProfile.enabled.is_(True)))
    if profile is not None:
        return ScopedVoice(profile.id, workspace_id, profile.provider_voice_id, profile.provider,
                           profile.model, profile.availability_revision)
    # 兼容：管理员下发的全局音色（VoicePool），按工作区分配校验。
    pool = db.scalar(select(VoicePool).join(WorkspaceVoiceAssignment, WorkspaceVoiceAssignment.voice_pool_id == VoicePool.id)
                     .where(VoicePool.id == voice_id, VoicePool.enabled.is_(True),
                            WorkspaceVoiceAssignment.workspace_id == workspace_id))
    if pool is None:
        raise ApiError(404, "voice_profile_not_found", "未找到可用音色。")
    return ScopedVoice(pool.id, workspace_id, pool.provider_voice_id, pool.provider,
                       pool.model, pool.availability_revision)


def read_or_reserve(request: Request, voice_id: str, *, fixture: bool) -> AudioResult | PreviewAttempt:
    with request.app.state.session_factory.begin() as db:
        if not fixture:
            reserve_sqlite_writer(db)
        voice = scoped_voice(db, request, voice_id, lock_scope=not fixture)
        if fixture:
            return AudioResult(fixture_audio(), 350)

        provider = TTSRouter.from_env()
        key = PreviewAudioKey(voice.workspace_id, voice.id, voice.provider_voice_id,
                              voice_revision=voice.availability_revision, provider=voice.provider, model=voice.model)
        cache_key = audio_fingerprint(key, provider.cache_profile)
        if cache_key is not None:
            cached = db.execute(select(VoicePreview.wav, VoicePreview.duration_ms, VoicePreview.sha256).where(
                VoicePreview.voice_profile_id == voice.id, VoicePreview.cache_key == cache_key,
            )).one_or_none()
            if cached is not None:
                audio = verified_audio(*cached, MAX_PREVIEW_MS)
                if audio is not None:
                    return audio
        if not provider.provider_configured(voice.provider) or cache_key is None:
            raise ApiError(503, "voice_preview_unconfigured", "音色试听语音服务尚未配置。")

        now = utc_now()
        last_attempted_at = db.scalar(
            select(func.max(VoicePreview.attempted_at))
            .join(VoiceProfile, VoiceProfile.id == VoicePreview.voice_profile_id)
            .where(VoiceProfile.workspace_id == voice.workspace_id)
        )
        if last_attempted_at is not None:
            wait = as_utc(last_attempted_at) + PREVIEW_COOLDOWN - now
            if wait > timedelta(0):
                raise ApiError(429, "voice_preview_cooldown", "请稍等片刻，再请求新的音色试听。",
                               {"retry_after_seconds": ceil(wait.total_seconds())})
        admission = reserve_provider_call(db, voice.workspace_id, "minimax")
        if admission == "exhausted":
            raise ApiError(429, "tts_quota_exhausted", "今日 MiniMax 调用额度已用完，已缓存的音频仍可使用。")
        if admission != "accepted":
            raise ApiError(404, "voice_profile_not_found", "未找到可用音色。")
        record = db.get(VoicePreview, voice.id)
        if record is None:
            record = VoicePreview(voice_profile_id=voice.id)
            db.add(record)
        record.attempt_id = new_id()
        record.attempted_at = now
        return PreviewAttempt(key, record.attempt_id, cache_key, provider)


def save_preview(request: Request, attempt: PreviewAttempt, audio: AudioResult, sha256: str) -> None:
    with request.app.state.session_factory.begin() as db:
        reserve_sqlite_writer(db)
        voice = scoped_voice(db, request, attempt.key.voice_profile_id, lock_scope=True)
        if (voice.workspace_id, voice.provider, voice.model, voice.provider_voice_id, voice.availability_revision) != (
            attempt.key.workspace_id, attempt.key.provider, attempt.key.model,
            attempt.key.provider_voice_id, attempt.key.voice_revision,
        ):
            raise ApiError(404, "voice_profile_not_found", "未找到可用音色。")
        record = db.get(VoicePreview, voice.id)
        if record is None or record.attempt_id != attempt.attempt_id:
            raise ApiError(502, "voice_preview_failed", "暂时无法生成音色试听，请稍后重试。")
        record.cache_key = attempt.cache_key
        record.wav = audio.wav
        record.sha256 = sha256
        record.duration_ms = audio.duration_ms


@router.post("/voice-profiles/{voice_id}/preview")
async def preview_voice(voice_id: str, request: Request):
    if await request.body():
        try:
            body = await request.json()
        except ValueError:
            body = None
        if body != {}:
            raise ApiError(422, "invalid_request", "音色试听只接受空请求体或空 JSON 对象。")

    state = request.app.state
    fixture = bool(state.settings.dev_mode and getattr(state, "runtime_fixture", False))
    result = await run_in_threadpool(read_or_reserve, request, voice_id, fixture=fixture)
    if isinstance(result, PreviewAttempt):
        try:
            audio = await synthesize_voice(result.provider, PREVIEW_TEXT, result.key.provider,
                                           result.key.provider_voice_id, result.key.model)
        except TtsError as error:
            if error.code == "tts_unconfigured":
                raise ApiError(503, "voice_preview_unconfigured", "音色试听语音服务尚未配置。") from None
            raise ApiError(502, "voice_preview_failed", "暂时无法生成音色试听，请稍后重试。") from None
        except TimeoutError:
            raise ApiError(502, "voice_preview_failed", "暂时无法生成音色试听，请稍后重试。") from None
        if not valid_audio(audio, MAX_PREVIEW_MS):
            raise ApiError(502, "voice_preview_failed", "暂时无法生成音色试听，请稍后重试。")
        digest = hashlib.sha256(audio.wav).hexdigest()
        await run_in_threadpool(save_preview, request, result, audio, digest)
    else:
        audio = result
        digest = hashlib.sha256(audio.wav).hexdigest()
    return success(request, {
        "voice_profile_id": voice_id, "format": "audio/wav", "source": "fixture" if fixture else "provider",
        "duration_ms": audio.duration_ms, "sha256": digest, "wav_base64": base64.b64encode(audio.wav).decode("ascii"),
    }, headers={"Cache-Control": "private, no-store"})
