"""Run an operator-approved, bounded speech prewarm batch."""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .adapters.minimax import TtsError
from .config import Settings
from .db import create_engine_for, reserve_sqlite_writer
from .models import Entitlement, Room, VoicePool, VoiceProfile, WorkspaceSettings, get_active_room_grant
from .provider_usage import reserve_provider_call
from .provision import ProvisionError, resolve_scope
from .security import account_state
from .tts_router import TTSRouter, load_overrides, synthesize_voice


@dataclass(frozen=True)
class PrewarmCommand:
    module: str
    description: str
    published_keys: Callable
    read_audio: Callable
    store_audio: Callable
    max_duration_ms: int | None = None


def options(command, argv):
    parser = argparse.ArgumentParser(prog=f"python -m app.{command.module}", description=command.description)
    parser.add_argument("--workspace", required=True, help="工作区 UUID 或唯一的商户所有者登录名")
    parser.add_argument("--actor", required=True, help="负责本次操作的平台管理员登录名")
    parser.add_argument("--room-key", required=True, help="已批准语音播报的抖音房间标识")
    parser.add_argument("--limit", type=int, default=20, help="本批最多生成的条数，范围 1–20")
    parser.add_argument("--apply", action="store_true", help="实际合成并保存，默认只预览")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 20:
        parser.error("每批限制须为 1–20 条")
    return args


def playback_scope(db, workspace_id, room_key, *, lock_entitlement=False):
    entitlement = db.get(Entitlement, workspace_id, with_for_update=lock_entitlement)
    if entitlement is None or account_state(entitlement) != "active":
        raise ProvisionError("目标工作区的服务资格无效。")
    grant = get_active_room_grant(db, workspace_id, room_key)
    if not grant or not grant.allow_playback:
        raise ProvisionError("目标房间没有有效的播报授权。")
    room_id = db.scalar(select(Room.id).where(Room.workspace_id == workspace_id,
                                              Room.platform == grant.platform, Room.room_key == room_key))
    if room_id is None:
        raise ProvisionError("工作区尚未添加目标房间。")
    voice = db.execute(select(VoiceProfile.id, VoiceProfile.provider_voice_id, VoiceProfile.availability_revision,
                             VoiceProfile.provider, VoiceProfile.model).join(
        WorkspaceSettings, WorkspaceSettings.voice_profile_id == VoiceProfile.id,
    ).where(WorkspaceSettings.workspace_id == workspace_id, VoiceProfile.workspace_id == workspace_id,
            VoiceProfile.enabled.is_(True))).one_or_none()
    if voice is None:
        # 全局音色池回退
        voice = db.execute(select(VoicePool.id, VoicePool.provider_voice_id, VoicePool.availability_revision,
                                  VoicePool.provider, VoicePool.model).join(
            WorkspaceSettings, WorkspaceSettings.voice_profile_id == VoicePool.id,
        ).where(WorkspaceSettings.workspace_id == workspace_id, VoicePool.enabled.is_(True))).one_or_none()
    if voice is None:
        raise ProvisionError("工作区没有可用的默认音色。")
    return room_id, voice


def plan_batch(engine, command, args, profile, counts):
    with Session(engine) as db:
        _, workspace_id, _ = resolve_scope(db, args.actor, args.workspace)
    with Session(engine) as db:
        room_id, voice = playback_scope(db, workspace_id, args.room_key)
        return pending_audio(db, command, workspace_id, room_id, voice, profile, args.limit, counts)


def pending_audio(db, command, workspace_id, room_id, voice, profile, limit, counts):
    pending = []
    with closing(command.published_keys(db, workspace_id, room_id, voice)) as keys:
        for key in keys:
            counts["inspected"] += 1
            if command.read_audio(db, key, profile) is not None:
                counts["cached"] += 1
                continue
            pending.append(key)
            if len(pending) == limit:
                break
    counts["pending"] = len(pending)
    return pending


def current_key_status(db, command, key, args, profile, *, lock_entitlement=False):
    try:
        _, workspace_id, _ = resolve_scope(db, args.actor, args.workspace)
        if workspace_id != key.workspace_id:
            return "stale"
        room_id, voice = playback_scope(db, workspace_id, args.room_key, lock_entitlement=lock_entitlement)
    except ProvisionError:
        return "stale"
    return audio_key_status(db, command, key, room_id, voice, profile)


def audio_key_status(db, command, key, room_id, voice, profile):
    workspace_id = key.workspace_id
    with closing(command.published_keys(db, workspace_id, room_id, voice, target=key)) as keys:
        if next(keys, None) != key:
            return "stale"
    return "cached" if command.read_audio(db, key, profile) is not None else "pending"


async def apply_batch(engine, command, args, pending, tts, profile, counts):
    for key in pending:
        with Session(engine) as db, db.begin():
            reserve_sqlite_writer(db)
            status = current_key_status(db, command, key, args, profile)
            if status == "pending":
                admission = reserve_provider_call(db, key.workspace_id, "minimax")
                if admission == "exhausted":
                    status = "quota_exhausted"
                elif admission == "expired":
                    status = "stale"
        if status != "pending":
            counts[status] += 1
            continue
        try:
            audio = await synthesize_voice(tts, key.text, key.provider, key.provider_voice_id, key.model,
                                           getattr(key, "emotion", None), getattr(key, "tts_instruction", None))
        except (TtsError, TimeoutError):
            counts["failed"] += 1
            continue
        if command.max_duration_ms is not None and audio.duration_ms > command.max_duration_ms:
            counts["failed"] += 1
            continue
        with Session(engine) as db, db.begin():
            reserve_sqlite_writer(db)
            status = current_key_status(db, command, key, args, profile, lock_entitlement=True)
            if status == "pending":
                status = "stored" if command.store_audio(db, key, profile, audio) else "stale"
        counts[status] += 1


def prewarm(command, argv, *, settings=None, tts=None) -> int:
    args = options(command, argv)
    if settings is None and not os.getenv("ZBZS_DATABASE_URL", "").strip():
        print("请显式设置目标数据库环境变量 ZBZS_DATABASE_URL。", file=sys.stderr)
        return 2
    counts = dict.fromkeys(("inspected", "cached", "pending", "stored", "stale", "failed", "quota_exhausted"), 0)
    try:
        engine = create_engine_for(settings or Settings.from_env())
        try:
            with Session(engine) as db:
                load_overrides(db)
            speech = tts if tts is not None else TTSRouter.from_env()
            profile = speech.cache_profile
            pending = plan_batch(engine, command, args, profile, counts)
            if args.apply and pending:
                provider_ready = (speech.provider_configured(pending[0].provider)
                                  if hasattr(speech, "provider_configured") else getattr(speech, "configured", True))
                if not provider_ready:
                    raise ProvisionError("语音服务未配置。")
                asyncio.run(apply_batch(engine, command, args, pending, speech, profile, counts))
        finally:
            engine.dispose()
    except ProvisionError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    except (SQLAlchemyError, OSError, ValueError, ImportError):
        print("预生成失败，请核对数据库连接、迁移和语音服务配置。", file=sys.stderr)
        return 1
    print(json.dumps({"mode": "apply" if args.apply else "preview", **counts}))
    return 1 if counts["failed"] or counts["quota_exhausted"] else 0
