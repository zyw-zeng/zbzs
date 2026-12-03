"""Explicit, private, bounded cache preparation from the merchant Web console."""

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from .accounts import Input
from .adapters.minimax import AudioResult, TtsError
from .audio_cache import valid_audio
from .contracts import ApiError, success
from .db import as_utc, iso, reserve_sqlite_writer, utc_now
from .faq_audio import MAX_FAQ_AUDIO_MS
from .models import IdempotencyRecord, Room, User, VoicePool, VoiceProfile, Workspace, WorkspaceSettings, get_active_room_grant
from .mutations import idempotent
from .prewarm_audio import audio_key_status, pending_audio
from .prewarm_faq import COMMAND as FAQ
from .prewarm_narration import COMMAND as NARRATION
from .provider_usage import reserve_provider_call
from .runtime import fixture_audio
from .security import WEB, get_principal, require_merchant
from .tts_router import TTSRouter, synthesize_voice


router = APIRouter()
BATCH_LIMIT = 3
BATCH_TTL = timedelta(seconds=60)
COOLDOWN = timedelta(seconds=15)
PRIVATE = {"Cache-Control": "private, no-store"}
FIXTURE_PROFILE = hashlib.sha256(b"zbzs-audio-preparation-fixture-v1").hexdigest()
COMMANDS = {"faq": FAQ, "narration": NARRATION}


class PreparationInput(Input):
    kind: Literal["faq", "narration"]
    settings_revision: int = Field(ge=1, strict=True)


@dataclass(frozen=True, slots=True)
class Batch:
    record_id: str
    room_id: str
    settings_revision: int
    expires_at: datetime
    keys: tuple
    result: dict


def preparation_fixture(request):
    return request.app.state.settings.dev_mode and getattr(request.app.state, "runtime_fixture", False)


def merchant(db, request, *, lock=False):
    actor = require_merchant(get_principal(request, db))
    if actor.aud != WEB:
        raise ApiError(403, "permission_denied", "请在商户网页确认准备音频。")
    if lock:
        # Account and room authorization updates lock user before workspace.
        db.scalar(select(User.id).where(User.id == actor.user_id).with_for_update(read=True, key_share=True))
        db.scalar(select(Workspace.id).where(Workspace.id == actor.workspace_id).with_for_update())
        db.expire_all()
        actor = require_merchant(get_principal(request, db))
    return actor


def room_voice(db, actor, room_id, revision, *, lock=False):
    room = db.scalar(select(Room).where(Room.id == room_id, Room.workspace_id == actor.workspace_id))
    if room is None:
        raise ApiError(404, "resource_not_found", "资源不存在")
    grant = get_active_room_grant(db, actor.workspace_id, room.room_key, room.platform)
    if grant is None or not grant.allow_playback or room.platform != "douyin":
        raise ApiError(403, "room_authorization_required", "房间没有有效的播报授权。")
    query = select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == actor.workspace_id)
    settings = db.scalar(query.with_for_update(read=True) if lock else query)
    if settings is None or settings.revision != revision:
        raise ApiError(409, "audio_preparation_scope_changed", "直播配置已变更，请刷新后重新确认。")
    vid = settings.voice_profile_id
    voice = None
    if vid:
        pool = db.get(VoicePool, vid)
        if pool is not None and pool.enabled:
            voice = pool
        else:
            profile = db.get(VoiceProfile, vid)
            if profile is not None and profile.enabled and profile.workspace_id == actor.workspace_id:
                voice = profile
    if voice is None:
        raise ApiError(409, "audio_preparation_scope_changed", "默认音色不可用，请刷新后重新确认。")
    return voice


def reserve_batch(request, room_id, data, command, profile, *, configured, provider_configured, fixture):
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        actor = merchant(db, request, lock=True)
        operation = f"room.audio_preparation:{actor.workspace_id}"
        rows = select(IdempotencyRecord).where(IdempotencyRecord.audience == WEB,
                                               IdempotencyRecord.operation == operation)
        key = request.headers.get("Idempotency-Key", "").strip()
        record_query = rows.where(IdempotencyRecord.actor_id == actor.user_id, IdempotencyRecord.key == key)
        batch = None

        def mutate():
            nonlocal batch
            voice = room_voice(db, actor, room_id, data.settings_revision, lock=True)
            if not configured:
                raise ApiError(503, "audio_preparation_unconfigured", "语音合成服务尚未配置。")
            if not fixture and not provider_configured(voice.provider):
                raise ApiError(503, "voice_provider_unavailable", "当前音色供应商尚未配置可用的合成服务。")
            result = {"room_id": room_id, "kind": data.kind, "source": "fixture" if fixture else "provider",
                      "status": "completed", "pending": 0, "stored": 0, "cached": 0,
                      "stale": 0, "failed": 0, "quota_exhausted": 0}
            counts = {"inspected": 0, "cached": 0, "pending": 0}
            now = utc_now()
            recent = db.scalar(rows.where(IdempotencyRecord.status.in_((200, 202)),
                                          IdempotencyRecord.created_at > now - BATCH_TTL)
                               .order_by(IdempotencyRecord.created_at.desc(), IdempotencyRecord.id.desc()).limit(1))
            if recent is not None:
                due = (datetime.fromisoformat(recent.result["expires_at"]) if recent.status == 202
                       else as_utc(recent.created_at) + COOLDOWN)
                if due > now:
                    busy = recent.status == 202
                    raise ApiError(429, "audio_preparation_busy" if busy else "audio_preparation_cooldown",
                                   "工作区有一批音频正在准备。" if busy else "请稍等片刻，再准备下一批。",
                                   {"retry_after_seconds": max(1, ceil((due - now).total_seconds()))})
            pending = pending_audio(db, command, actor.workspace_id, room_id, voice, profile, BATCH_LIMIT, counts)
            result.update(cached=counts["cached"], pending=counts["pending"])
            if not pending:
                return 200, result, PRIVATE
            record = db.scalar(record_query)
            record.created_at = utc_now()
            expires_at = as_utc(record.created_at) + BATCH_TTL
            result.update(status="running", expires_at=iso(expires_at), retry_after_seconds=2)
            batch = Batch(record.id, room_id, data.settings_revision, expires_at, tuple(pending), result)
            return 202, result, PRIVATE

        response = idempotent(request, db, actor, operation, {"room_id": room_id, **data.model_dump()}, mutate)
        response.headers.update(PRIVATE)
        if batch is None and response.status_code == 202:
            saved = db.scalar(record_query)
            if utc_now() >= datetime.fromisoformat(saved.result["expires_at"]):
                result = {k: value for k, value in saved.result.items() if k != "retry_after_seconds"}
                result["status"] = "expired"
                return success(request, result, headers={**PRIVATE, "Idempotency-Replayed": "true"}), None
        return response, batch


def process_key(request, batch, command, key, profile, *, audio=None, reserve=False):
    write = audio is not None or reserve
    with request.app.state.session_factory.begin() as db:
        if write:
            reserve_sqlite_writer(db)
        try:
            actor = merchant(db, request, lock=write)
            voice = room_voice(db, actor, batch.room_id, batch.settings_revision, lock=write)
        except ApiError:
            return "stale"
        if utc_now() >= batch.expires_at:
            return "stale"
        status = audio_key_status(db, command, key, batch.room_id, voice, profile)
        if status != "pending":
            return status
        if audio is not None:
            return "stored" if command.store_audio(db, key, profile, audio) else "stale"
        if reserve:
            admission = reserve_provider_call(db, actor.workspace_id, "minimax", deadline=batch.expires_at)
            if admission == "exhausted":
                return "quota_exhausted"
            if admission == "expired":
                return "stale"
        return status


def complete_batch(request, batch, result):
    with request.app.state.session_factory.begin() as db:
        reserve_sqlite_writer(db)
        record = db.get(IdempotencyRecord, batch.record_id, with_for_update=True)
        record.status, record.result = 200, result


@router.post("/rooms/{room_id}/audio-preparation")
async def prepare_audio(room_id: str, data: PreparationInput, request: Request):
    if "\0" in room_id:
        raise ApiError(404, "resource_not_found", "资源不存在")
    fixture = preparation_fixture(request)
    speech = TTSRouter.from_env()
    profile = FIXTURE_PROFILE if fixture else speech.cache_profile
    command = COMMANDS[data.kind]
    response, batch = await run_in_threadpool(reserve_batch, request, room_id, data, command, profile,
                                               configured=fixture or speech.configured,
                                               provider_configured=speech.provider_configured, fixture=fixture)
    if batch is None:
        return response
    result = {k: v for k, v in batch.result.items() if k != "retry_after_seconds"}
    for key in batch.keys:
        status = await run_in_threadpool(process_key, request, batch, command, key, profile, reserve=not fixture)
        if status == "pending":
            try:
                remaining = (batch.expires_at - utc_now()).total_seconds()
                if remaining <= 0:
                    result["stale"] += 1
                    continue
                async with asyncio.timeout(remaining):
                    audio = (AudioResult(fixture_audio(), 350) if fixture else
                             await synthesize_voice(speech, key.text, key.provider,
                                                    key.provider_voice_id, key.model))
            except (TtsError, TimeoutError):
                status = "failed"
            else:
                status = (await run_in_threadpool(process_key, request, batch, command, key, profile, audio=audio)
                          if valid_audio(audio, command.max_duration_ms or MAX_FAQ_AUDIO_MS) else "failed")
        result[status] += 1
    result["status"] = "completed" if utc_now() < batch.expires_at else "expired"
    await run_in_threadpool(complete_batch, request, batch, result)
    return success(request, result, headers=PRIVATE)
