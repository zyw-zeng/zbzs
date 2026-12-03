import hashlib
import io
import math
import os
import struct
import wave
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .contracts import ApiError, success
from .db import get_db, reserve_sqlite_writer
from .models import (
    AuditEvent, AuthSession, Installation, Room, RoomGrant, User, Workspace, WorkspaceSettings,
    active_room_grant_filter, get_active_room_grant,
)
from .narration_runtime import (
    NARRATION_ORIGIN, current_task_content, default_voice_is_enabled, disable_narration, enable_narration, enabled_voice,
    narration_current, task_voice_available,
)
from .playback_snapshot import playback_snapshot
from .reply_decisions import ReplyDecision, determine_reply
from .runtime_contracts import DEVICE_TRANSFER_EVENT, OPEN_TASKS, SIGNAL_TIMEOUT, VOICE_DISABLED, safe_status_reason_code, utc
from .runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackTask, RuntimeRequest
from .runtime_source_config import SourceConfig
from .security import ANDROID, Principal, authenticate_token, get_principal, require_android, require_device, require_merchant

router = APIRouter()
Db = Annotated[Session, Depends(get_db)]
Android = Annotated[Principal, Depends(require_android)]
Device = Annotated[Principal, Depends(require_device)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
OCCUPIED = ("starting", "active", "paused", "stopping")
TRANSFERABLE = ("active", "paused")
LEASE_DURATION = timedelta(seconds=6)
SOURCE_START_TIMEOUT = timedelta(seconds=12)
TASK_LIFETIME = timedelta(seconds=12)
DUPLICATE_QUESTION_WINDOW = timedelta(seconds=8)
MAX_DEVICE_MEDIA_BYTES = 4_000_000  # Android's maximum declared WAV size.


class SessionStart(BaseModel):
    room_id: str
    device_id: str
    mode: Literal["shadow", "attended"] = "shadow"
    narration_enabled: bool = False


class Control(BaseModel):
    action: Literal["start", "pause", "resume", "takeover", "stop", "narration_on", "narration_off"]
    expected_generation: int = Field(ge=0)
    reason: str | None = Field(default=None, max_length=200)


class DeviceTransfer(BaseModel):
    device_id: str = Field(min_length=1, max_length=36)
    expected_generation: int = Field(ge=0)


class CommentText(BaseModel):
    text: str = Field(min_length=1, max_length=400)


def id_value() -> str:
    return str(uuid4())


def stamp(value: datetime | None) -> str | None:
    return utc(value).isoformat() if value else None


def session_view(row: LiveSession) -> dict:
    return {
        "id": row.id, "room_id": row.room_id, "room_label": row.room_label,
        "device_id": row.device_id, "mode": row.mode, "status": row.status,
        "status_reason_code": safe_status_reason_code(row.status_reason_code),
        "generation": row.generation, "platform_session_id": row.platform_session_id, "source": row.source,
        "started_at": stamp(row.started_at), "ended_at": stamp(row.ended_at),
        "transfer_ready_at": stamp(row.transfer_ready_at),
        "stop_confirmation": row.stop_confirmation,
        "narration_enabled": row.narration_enabled, "narration_position": row.narration_position,
    }


def session_for(db: Session, principal: Principal, session_id: str, *, lock: bool = False) -> LiveSession:
    row = db.get(LiveSession, session_id, with_for_update=lock)
    if row is None or row.workspace_id != principal.workspace_id:
        raise ApiError(404, "session_not_found", "场次不存在。")
    return row


def lock_installation(db: Session, actor: Principal, installation_id) -> Installation | None:
    return db.scalar(select(Installation).where(
        Installation.id == installation_id, Installation.workspace_id == actor.workspace_id,
        Installation.user_id == actor.user_id,
    ).with_for_update())


def lock_scene_writer(db: Session, actor: Principal, request: Request, *, lock_workspace: bool = False) -> Principal:
    # Credential changes lock the user before scenes. Our control receipt also references that user.
    db.scalar(select(User.id).where(User.id == actor.user_id).with_for_update(read=True, key_share=True))
    if lock_workspace:
        # Serialize authorization and voice availability changes before locking an installation or scene.
        db.scalar(select(Workspace.id).where(Workspace.id == actor.workspace_id).with_for_update(read=True))
    db.expire_all()
    return require_android(require_merchant(get_principal(request, db)))


def room_grant(db: Session, row: LiveSession, now: datetime):
    return get_active_room_grant(db, row.workspace_id, row.platform_room_key, now=now)


def controller_valid_until(db: Session, row: LiveSession, now: datetime) -> datetime | None:
    controller = db.get(AuthSession, row.controller_session_id)
    if (not controller or controller.user_id != row.user_id or controller.workspace_id != row.workspace_id
            or controller.audience != ANDROID or controller.revoked_at is not None):
        return None
    deadline = utc(controller.expires_at)
    return deadline if deadline > now else None


def device_route_ready(db: Session, workspace_id: str, device_id: str, now: datetime) -> bool:
    signal = db.get(DeviceSignal, device_id)
    return bool(signal and signal.workspace_id == workspace_id and signal.usb_ready and signal.is_fresh(now))


def prior_request(db: Session, actor: Principal, operation: str, key: str, payload: BaseModel):
    exclude = {"narration_enabled"} if isinstance(payload, SessionStart) and not payload.narration_enabled else None
    digest = hashlib.sha256(payload.model_dump_json(exclude=exclude).encode()).hexdigest()
    record = db.scalar(select(RuntimeRequest).where(
        RuntimeRequest.user_id == actor.user_id, RuntimeRequest.operation == operation, RuntimeRequest.key == key,
    ))
    if record and record.digest != digest:
        raise ApiError(409, "idempotency_conflict", "请为不同内容使用新的幂等键。")
    return record, digest


def save_request(db: Session, actor: Principal, operation: str, key: str, digest: str, row: LiveSession, now: datetime):
    db.add(RuntimeRequest(id=id_value(), user_id=actor.user_id, operation=operation, key=key, digest=digest, resource_id=row.id, created_at=now))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        saved = db.scalar(select(RuntimeRequest).where(
            RuntimeRequest.user_id == actor.user_id, RuntimeRequest.operation == operation, RuntimeRequest.key == key,
        ))
        if saved and saved.digest == digest:
            return session_for(db, actor, saved.resource_id)
        raise ApiError(409, "live_conflict", "房间、设备或操作状态已变化，请刷新。") from None
    return row


def incident(db: Session, row: LiveSession, code: str, now: datetime) -> None:
    db.add(LiveIncident(id=id_value(), session_id=row.id, code=code, occurred_at=now))


def invalidate(db: Session, row: LiveSession, next_status: str, *, reason: str, retain_lease: bool = False) -> None:
    # Retrying stop must preserve the reason that began the transition.
    if row.status != "stopping" or next_status != "stopping":
        row.status_reason_code = safe_status_reason_code(reason)
    row.status = next_status
    row.generation += 1
    row.lease_id = None
    row.source_owner = None
    row.source_expires_at = None
    # A later stop must preserve occupancy until the last issued deadline or device confirmation.
    if not retain_lease and next_status != "paused":
        row.lease_expires_at = None
    db.execute(update(PlaybackTask).where(
        PlaybackTask.session_id == row.id, PlaybackTask.status.in_(OPEN_TASKS),
    ).values(status="stopped"))
    db.execute(update(CommentEvent).where(
        CommentEvent.session_id == row.id, CommentEvent.decision.in_(("model_pending", "model_running")),
    ).values(decision="fallback", reply_action="fallback", reason_code="model_cancelled"))


def pause_for_disabled_voice(db: Session, workspace_id: str, voice_id: str, *, was_default: bool) -> None:
    # Recheck any open voice-bound task after taking its scene lock, including tasks queued by a concurrent worker.
    rows = db.scalars(select(LiveSession).where(
        LiveSession.workspace_id == workspace_id, LiveSession.mode == "attended",
        LiveSession.status.in_(("starting", "active")),
    ).order_by(LiveSession.id).with_for_update()).all()
    now = datetime.now(UTC)
    for row in rows:
        if not was_default and not db.scalar(select(PlaybackTask.id).where(
            PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation,
            PlaybackTask.voice_profile_id == voice_id, PlaybackTask.status.in_(OPEN_TASKS),
        ).limit(1)):
            continue
        invalidate(db, row, "paused", reason=VOICE_DISABLED)
        disable_narration(db, row)
        incident(db, row, VOICE_DISABLED, now)


def transfer_protection_active(row: LiveSession, now: datetime) -> bool:
    return row.transfer_ready_at is not None and utc(row.transfer_ready_at) > now


def complete_lease_stop(row: LiveSession, now: datetime) -> None:
    row.status = "ended"
    row.ended_at = now
    row.lease_expires_at = None
    row.stop_confirmation = "lease_expired"


def stop_can_expire(row: LiveSession, now: datetime) -> bool:
    return row.status == "stopping" and not transfer_protection_active(row, now) and (
        not row.lease_expires_at or utc(row.lease_expires_at) <= now
    )


def finish_stop(row: LiveSession, now: datetime) -> bool:
    if stop_can_expire(row, now):
        complete_lease_stop(row, now)
        return True
    return False


def request_scene_stop(db: Session, row: LiveSession, now: datetime, *, reason: str) -> None:
    if row.status == "ready":
        # Drafts never held the room or device; ending them must not acquire either slot.
        invalidate(db, row, "ended", reason=reason)
        complete_lease_stop(row, now)
    else:
        invalidate(db, row, "stopping", reason=reason, retain_lease=True)
        finish_stop(row, now)


def expire_active(db: Session, row: LiveSession, now: datetime) -> None:
    if finish_stop(row, now):
        return
    if row.source == "douyinlive" and row.status in ("starting", "active") and (
        not row.source_expires_at or utc(row.source_expires_at) <= now
    ):
        invalidate(db, row, "paused", reason="source_lease_expired")
        incident(db, row, "source_lease_expired", now)
    if row.status == "active" and row.mode == "attended" and (not row.lease_expires_at or utc(row.lease_expires_at) <= now):
        invalidate(db, row, "paused", reason="lease_expired")
        incident(db, row, "lease_expired", now)


@router.post("/app/sessions")
def create_session(payload: SessionStart, request: Request, db: Db, actor: Android, key: Key):
    actor = lock_scene_writer(db, actor, request, lock_workspace=True)
    record, digest = prior_request(db, actor, "create_session", key, payload)
    if record:
        return success(request, session_view(session_for(db, actor, record.resource_id)), status=201)
    room = db.get(Room, payload.room_id)
    if not room or room.workspace_id != actor.workspace_id:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    device = lock_installation(db, actor, payload.device_id)
    if not device:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    if device.revoked_at is not None:
        raise ApiError(403, "installation_revoked", "此安装实例已停用")
    now = datetime.now(UTC)
    row = LiveSession(
        id=id_value(), workspace_id=room.workspace_id, room_id=room.id, device_id=device.id,
        room_label=room.label, platform_room_key=room.room_key, user_id=actor.user_id,
        controller_session_id=actor.session_id, mode=payload.mode, status="ready", created_at=now,
        source="fixture" if request.app.state.runtime_fixture else "douyinlive",
    )
    grant = room_grant(db, row, now)
    if grant is None:
        raise ApiError(403, "room_authorization_required", "房间没有有效授权，请联系管理员核对。")
    if row.mode == "attended" and not grant.allow_playback:
        raise ApiError(403, "room_authorization_required", "房间目前仅允许观察。请选择影子模式，或请管理员核对送音授权。")
    if payload.narration_enabled:
        require_narration(db, row, now)
    db.add(row)
    return success(request, session_view(save_request(db, actor, "create_session", key, digest, row, now)), status=201)


def scene_recovery_scope(request: Request) -> Iterator[tuple[Session, Principal]]:
    # Scene reads can settle expired leases, so reserve the SQLite writer before authentication reads.
    with request.app.state.session_factory() as db:
        reserve_sqlite_writer(db)
        yield db, require_android(require_merchant(get_principal(request, db)))


SceneRecovery = Annotated[tuple[Session, Principal], Depends(scene_recovery_scope)]


@router.get("/app/sessions/current")
def current_session(device_id: str, request: Request, scope: SceneRecovery):
    db, actor = scope
    row = db.scalar(select(LiveSession).where(
        LiveSession.device_id == device_id, LiveSession.workspace_id == actor.workspace_id,
        LiveSession.user_id == actor.user_id, LiveSession.status.in_(OCCUPIED),
    ).with_for_update())
    view = None
    if row:
        now = datetime.now(UTC)
        expire_active(db, row, now)
        if row.status in OCCUPIED:
            view = {**session_view(row), "playback": playback_snapshot(db, row, now)}
        db.commit()
    return success(request, view, headers={"Cache-Control": "private, no-store"})


@router.get("/app/sessions/transferable")
def transferable_sessions(request: Request, db: Db, actor: Android,
                          device_id: str = Query(min_length=1, max_length=36),
                          limit: int = Query(30, ge=1, le=100)):
    device = db.get(Installation, device_id)
    if device is None or device.workspace_id != actor.workspace_id or device.user_id != actor.user_id:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    if device.revoked_at is not None:
        raise ApiError(403, "installation_revoked", "此安装实例已停用")
    now = datetime.now(UTC)
    rows = db.scalars(select(LiveSession).join(RoomGrant, and_(
        RoomGrant.workspace_id == LiveSession.workspace_id, RoomGrant.platform == "douyin",
        RoomGrant.room_key == LiveSession.platform_room_key,
    )).where(
        LiveSession.workspace_id == actor.workspace_id, LiveSession.user_id == actor.user_id,
        LiveSession.device_id != device.id, LiveSession.mode == "attended", LiveSession.status.in_(TRANSFERABLE),
        LiveSession.started_at.is_not(None), LiveSession.platform_session_id.is_not(None),
        active_room_grant_filter(now), RoomGrant.allow_playback.is_(True),
    ).order_by(LiveSession.started_at.desc(), LiveSession.id.desc()).limit(limit)).all()
    return success(request, {"items": [session_view(row) for row in rows]}, headers={"Cache-Control": "private, no-store"})


@router.get("/app/sessions/{session_id}")
def get_session(session_id: str, request: Request, scope: SceneRecovery):
    db, actor = scope
    row = session_for(db, actor, session_id, lock=True)
    now = datetime.now(UTC)
    expire_active(db, row, now)
    view = {**session_view(row), "playback": playback_snapshot(db, row, now)}
    db.commit()
    return success(request, view, headers={"Cache-Control": "private, no-store"})


@router.get("/app/sessions/{session_id}/comments")
def session_comments(session_id: str, request: Request, db: Db, actor: Android, limit: int = Query(30, ge=1, le=100)):
    row = session_for(db, actor, session_id)
    return success(request, {"items": recent_comments(db, row.id, limit)})


def recent_comments(db, session_id, limit):
    events = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id, CommentEvent.source != NARRATION_ORIGIN)
                        .order_by(CommentEvent.received_at.desc(), CommentEvent.id.desc()).limit(limit))
    return [{
        "id": event.id, "text": event.text, "source_at": stamp(event.source_at),
        "received_at": stamp(event.received_at), "decision": event.decision,
        "action": event.reply_action, "reason_code": event.reason_code, "evidence": event.evidence,
    } for event in events]


def require_narration(db, row, now):
    grant = room_grant(db, row, now)
    if row.mode != "attended" or not grant or not grant.allow_playback:
        raise ApiError(403, "narration_forbidden", "连续讲解只在获准送音的场次中启用。")
    if not enable_narration(db, row):
        raise ApiError(409, "narration_unavailable", "本房间暂无已发布的话术。")


@router.post("/app/sessions/{session_id}/device-transfer")
def transfer_session_device(session_id: str, payload: DeviceTransfer, request: Request, db: Db, actor: Android, key: Key):
    # Account and room revocations lock these audit parents before touching their scenes.
    db.scalar(select(User.id).where(User.id == actor.user_id).with_for_update(read=True, key_share=True))
    db.scalar(select(Workspace.id).where(Workspace.id == actor.workspace_id).with_for_update(read=True, key_share=True))
    db.expire_all()
    actor = require_android(require_merchant(get_principal(request, db)))
    # Starting and revoking installations take this lock before locking a scene.
    device = lock_installation(db, actor, payload.device_id)
    if device is None:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    row = session_for(db, actor, session_id, lock=True)
    if row.user_id != actor.user_id:
        raise ApiError(404, "session_not_found", "场次不存在。")
    operation = "device_transfer:" + row.id
    record, digest = prior_request(db, actor, operation, key, payload)
    if record:
        return success(request, session_view(row))
    if device.revoked_at is not None:
        raise ApiError(403, "installation_revoked", "此安装实例已停用")
    if row.generation != payload.expected_generation:
        raise ApiError(409, "generation_conflict", "场次代次已更新。", {"current_generation": row.generation})
    if (row.device_id == device.id or row.mode != "attended" or row.status not in TRANSFERABLE
            or not row.started_at or not row.platform_session_id):
        raise ApiError(409, "transfer_not_available", "当前场次无法转移到此设备。")

    # An expired stop frees the destination even before its device or worker polls again.
    prior_stop = db.scalar(select(LiveSession).where(
        LiveSession.device_id == device.id, LiveSession.workspace_id == row.workspace_id,
        LiveSession.status == "stopping",
    ).with_for_update())
    now = datetime.now(UTC)
    grant = room_grant(db, row, now)
    if not grant or not grant.allow_playback:
        raise ApiError(403, "room_authorization_required", "房间权限不允许当前模式。")
    if not device_route_ready(db, row.workspace_id, device.id, now):
        raise ApiError(409, "device_route_unavailable", "请在备用 Android 连接并确认 USB 音频路由。")
    if prior_stop is not None:
        finish_stop(prior_stop, now)
    occupied = db.scalar(select(LiveSession.id).where(
        LiveSession.device_id == device.id, LiveSession.status.in_(OCCUPIED),
    ).limit(1))
    if occupied:
        raise ApiError(409, "device_busy", "备用设备已有场次，请结束该场次后重试。")

    previous_device_id = row.device_id
    transfer_until = now + LEASE_DURATION
    for deadline in (row.transfer_ready_at, row.lease_expires_at):
        if deadline is not None:
            transfer_until = max(transfer_until, utc(deadline))
    invalidate(db, row, "paused", reason=DEVICE_TRANSFER_EVENT)
    disable_narration(db, row)
    row.device_id = device.id
    row.controller_session_id = actor.session_id
    row.transfer_ready_at = transfer_until
    row.lease_expires_at = None
    incident(db, row, DEVICE_TRANSFER_EVENT, now)
    db.add(AuditEvent(
        actor_id=actor.user_id, target_id=actor.user_id, workspace_id=actor.workspace_id,
        action="session_device_transferred", request_id=request.state.request_id,
        changes={"session_id": row.id, "previous_device_id": previous_device_id,
                 "device_id": device.id, "generation": row.generation},
    ))
    return success(request, session_view(save_request(db, actor, operation, key, digest, row, now)))


@router.post("/app/sessions/{session_id}/controls")
def control_session(session_id: str, payload: Control, request: Request, db: Db, actor: Android, key: Key):
    operation = "session:" + session_id
    action = payload.action
    starting = action in {"start", "resume"}
    actor = lock_scene_writer(db, actor, request, lock_workspace=starting)
    device = None
    if starting:
        device_id = select(LiveSession.device_id).where(LiveSession.id == session_id).scalar_subquery()
        # Device revocation takes the installation lock before touching its scenes.
        device = lock_installation(db, actor, device_id)
    row = session_for(db, actor, session_id, lock=True)
    if row.user_id != actor.user_id:
        raise ApiError(403, "session_control_forbidden", "该场次由其他成员控制。")
    now = datetime.now(UTC)
    transferred_control_mismatch = row.transfer_ready_at is not None and row.controller_session_id != actor.session_id
    if transferred_control_mismatch:
        controller_changed = ApiError(409, "session_controller_changed", "场次已转移，请使用接管设备控制。")
        if row.status not in {"paused", "stopping", "ended"}:
            raise controller_changed
        previous = db.get(AuthSession, row.controller_session_id)
        if previous is not None and previous.revoked_at is None and utc(previous.expires_at) > now:
            raise controller_changed
        if action != "stop":
            if row.status == "paused":
                raise ApiError(409, "session_controller_expired",
                               "原场次的控制登录已失效。请先结束助播，再准备并手动启动新场次。")
            raise controller_changed
        # An end-only retry belongs to the login that made it. Keep the original controller on the scene.
        operation = f"transferred_end:{row.id}:{actor.session_id}"
    record, digest = prior_request(db, actor, operation, key, payload)
    if record:
        # A command retry reports the current scene, including elapsed leases.
        expire_active(db, row, now)
        view = session_view(row)
        db.commit()
        return success(request, view, status=202 if action in {"start", "stop"} else 200)
    if transferred_control_mismatch:
        if row.status != "paused":
            raise controller_changed
        if transfer_protection_active(row, now):
            raise ApiError(409, "device_transfer_wait", "旧设备播放租约仍在等待结束。",
                           {"transfer_ready_at": stamp(row.transfer_ready_at)})
    expire_active(db, row, now)
    if row.generation != payload.expected_generation:
        db.commit()
        raise ApiError(409, "generation_conflict", "场次代次已更新。", {"current_generation": row.generation})
    if action in {"start", "resume"}:
        if not device:
            raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
        if device.id != row.device_id:
            raise ApiError(409, "session_controller_changed", "场次已转移，请使用接管设备控制。")
        if device.revoked_at is not None:
            raise ApiError(403, "installation_revoked", "此安装实例已停用")
        if row.status != ("ready" if action == "start" else "paused"):
            raise ApiError(409, "session_state_conflict", "当前状态不允许开场或恢复。")
        if action == "resume" and transfer_protection_active(row, now):
            raise ApiError(409, "device_transfer_wait", "旧设备播放租约仍在等待结束。",
                           {"transfer_ready_at": stamp(row.transfer_ready_at)})
        if ((row.source == "douyinlive" and request.app.state.runtime_source is None)
                or (row.source == "fixture" and not request.app.state.runtime_fixture)):
            raise ApiError(409, "comment_source_unavailable", "当前未接入可用的评论源。")
        if row.source == "douyinlive" and row.mode == "attended" and not request.app.state.runtime_source.timestamp_unit:
            raise ApiError(409, "source_timing_unverified", "当前来源的评论时间尚未核对。可先使用影子观察。")
        grant = room_grant(db, row, now)
        if not grant or row.mode == "attended" and not grant.allow_playback:
            raise ApiError(403, "room_authorization_required", "房间权限不允许当前模式。")
        if row.source == "douyinlive" and row.mode == "attended" and not default_voice_is_enabled(db, row.workspace_id):
            raise ApiError(409, "voice_unavailable", "请先为工作区选择已启用的默认音色。")
        if row.mode == "attended" and not device_route_ready(db, row.workspace_id, row.device_id, now):
            raise ApiError(409, "device_route_unavailable", "请在 Android 连接并确认 USB 音频路由。")
        stale = db.scalars(select(LiveSession).where(
            LiveSession.id != row.id, LiveSession.status == "stopping",
            (LiveSession.device_id == row.device_id) | (LiveSession.platform_room_key == row.platform_room_key),
        ).with_for_update())
        for other in stale:
            finish_stop(other, now)
        db.flush()
        row.generation += 1
        row.controller_session_id = actor.session_id
        if row.narration_enabled and not narration_current(db, row):
            disable_narration(db, row)
        row.status = "starting"
        row.status_reason_code = None
        if row.source == "fixture":
            row.status = "active"
            row.started_at = row.started_at or now
            row.platform_session_id = row.platform_session_id or "fixture-" + row.id
            if row.mode == "attended":
                row.lease_id = id_value()
                row.lease_expires_at = lease_deadline(now, actor.valid_until, grant, auth_expires_at=actor.auth_session.expires_at)
        else:
            row.source_expires_at = now + SOURCE_START_TIMEOUT
    elif action in {"narration_on", "narration_off"} and row.status == "active" and row.mode == "attended":
        if action == "narration_on":
            require_narration(db, row, now)
        else:
            disable_narration(db, row)
    elif action in {"pause", "takeover"} and row.status in {"starting", "active"}:
        invalidate(db, row, "paused", reason="user_paused" if action == "pause" else "manual_takeover")
    elif action == "stop" and row.status in {"ready", *OCCUPIED}:
        request_scene_stop(db, row, now, reason="user_stopped")
    else:
        raise ApiError(409, "session_state_conflict", "当前状态不允许此操作。")
    row = save_request(db, actor, operation, key, digest, row, now)
    return success(request, session_view(row), status=202 if action in {"start", "stop"} else 200)


def lease_deadline(now, valid_until, grant, source_expires_at=None, *, auth_expires_at=None):
    cutoffs = [now + LEASE_DURATION]
    for value in (valid_until, grant.valid_until, source_expires_at, auth_expires_at):
        if value:
            cutoffs.append(utc(value))
    return min(cutoffs)


def queue_has_room(db, row, now):
    waiting = db.scalar(select(func.count()).select_from(PlaybackTask).where(
        PlaybackTask.session_id == row.id, PlaybackTask.status.in_(OPEN_TASKS), PlaybackTask.expires_at > now,
        PlaybackTask.kind == "reply",
    ))
    return waiting < 5


def reply_queue_blocked(db, row, event, reply, voice_profile_id, now):
    """Record a suppressed reply and leave the source event in history."""
    recent = db.execute(select(CommentEvent.text, CommentEvent.evidence).join(
        PlaybackTask, PlaybackTask.comment_id == CommentEvent.id,
    ).where(
        PlaybackTask.session_id == row.id, PlaybackTask.generation == row.generation,
        PlaybackTask.kind == "reply", PlaybackTask.created_at > now - DUPLICATE_QUESTION_WINDOW,
        PlaybackTask.created_at <= now, PlaybackTask.voice_profile_id == voice_profile_id,
        PlaybackTask.answer == reply.answer,
        or_(PlaybackTask.status == "completed", and_(PlaybackTask.status.in_(OPEN_TASKS), PlaybackTask.expires_at > now)),
    ))
    question = " ".join(event.text.casefold().split())
    if any(evidence == reply.evidence and " ".join(text.casefold().split()) == question for text, evidence in recent):
        reason = "duplicate_question"
    elif not queue_has_room(db, row, now):
        reason = "queue_full"
    else:
        return False
    event.decision = reason
    ReplyDecision("ignore", reason, evidence=reply.evidence).record(event)
    return True


def fixture_audio() -> bytes:
    stream = io.BytesIO()
    frames = bytearray()
    for sample in range(8400):
        frames.extend(struct.pack("<h", int(1300 * math.sin(2 * math.pi * 440 * sample / 24000))))
    with wave.open(stream, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(frames)
    return stream.getvalue()


@router.post("/app/sessions/{session_id}/fixture-comments")
def fixture_comment(session_id: str, payload: CommentText, request: Request, db: Db, actor: Android):
    if not request.app.state.runtime_fixture:
        raise ApiError(404, "fixture_unavailable", "联调入口未启用。")
    row = session_for(db, actor, session_id, lock=True)
    now = datetime.now(UTC)
    expire_active(db, row, now)
    if row.user_id != actor.user_id or row.source != "fixture" or row.status != "active" or not room_grant(db, row, now):
        db.commit()
        raise ApiError(409, "session_inactive", "当前场次无法处理评论。")
    text = payload.text.strip()
    if not text:
        raise ApiError(422, "empty_comment", "评论正文不能为空。")
    reply = determine_reply(db, row, text, now)
    decision = "shadow" if row.mode == "shadow" else "queued" if reply.answer else "fallback"
    event = CommentEvent(id=id_value(), session_id=row.id, text=text, source="fixture", received_at=now, decision=decision)
    if decision == "shadow" and reply.answer:
        ReplyDecision("ignore", "shadow_mode", evidence=reply.evidence).record(event)
    else:
        reply.record(event)
    db.add(event)
    task = None
    if decision == "queued":
        settings = db.get(WorkspaceSettings, row.workspace_id)
        if settings.voice_profile_id and enabled_voice(db, row.workspace_id, settings.voice_profile_id) is None:
            event.decision = "voice_unavailable"
            ReplyDecision("ignore", "voice_unavailable", evidence=reply.evidence).record(event)
        elif not reply_queue_blocked(db, row, event, reply, settings.voice_profile_id, now):
            audio = fixture_audio()
            task = PlaybackTask(
                id=id_value(), session_id=row.id, comment_id=event.id, answer=reply.answer,
                delivery_device_id=row.device_id,
                generation=row.generation, faq_revision=faq_revision(reply), config_revision=settings.revision,
                voice_profile_id=settings.voice_profile_id, expires_at=reply_deadline(now, reply), created_at=now,
                audio_sha256=hashlib.sha256(audio).hexdigest(), audio_size=len(audio), duration_ms=350,
            )
            directory = request.app.state.runtime_media
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{task.id}.wav").write_bytes(audio)
            task.audio_ready_at = datetime.now(UTC)
            db.add(task)
    db.commit()
    return success(request, {"event_id": event.id, "decision": event.decision, "task_id": task.id if task else None})


def faq_revision(reply: ReplyDecision) -> int:
    return reply.evidence["revision"] if reply.evidence["type"] == "faq" else 0


def reply_deadline(received_at: datetime, reply: ReplyDecision) -> datetime:
    deadline = received_at + TASK_LIFETIME
    return min(deadline, reply.expires_at) if reply.expires_at else deadline


def playback_session(db, session_id, device, now, *, lock=False):
    row = db.get(LiveSession, session_id, with_for_update=lock)
    if not row or row.workspace_id != device.workspace_id or row.device_id != device.installation_id:
        return None
    if device.authenticated_until <= now or controller_valid_until(db, row, now) is None:
        return None
    if row.source == "douyinlive" and (not row.source_expires_at or utc(row.source_expires_at) <= now):
        return None
    grant = room_grant(db, row, now)
    if row.status != "active" or row.mode != "attended" or not row.lease_id or not row.lease_expires_at or utc(row.lease_expires_at) <= now or not grant or not grant.allow_playback:
        return None
    if not device_route_ready(db, row.workspace_id, row.device_id, now):
        return None
    return row


@router.get("/devices/media/{media_id}")
def device_media(media_id: str, task_id: str, request: Request, db: Db, device: Device):
    task = db.get(PlaybackTask, task_id) if media_id == task_id else None
    now = datetime.now(UTC)
    row = playback_session(db, task.session_id, device, now) if task else None
    if (not task or not row or task.generation != row.generation
            or task.delivery_device_id not in {None, device.installation_id}
            or task.status not in {"dispatched", "accepted", "playing"} or utc(task.expires_at) <= now):
        raise ApiError(404, "media_not_available", "音频不再可用。")
    if not task_voice_available(db, row, task) or not current_task_content(db, row, task, now):
        raise ApiError(404, "media_not_available", "音频不再可用。")
    path = request.app.state.runtime_media / f"{task.id}.wav"
    if not 44 <= task.audio_size <= MAX_DEVICE_MEDIA_BYTES:
        raise ApiError(404, "media_not_available", "音频不再可用。")
    try:
        if not path.is_file():
            raise ApiError(404, "media_not_available", "音频不再可用。")
        with path.open("rb") as audio:
            content = audio.read(task.audio_size + 1)
    except OSError:
        raise ApiError(404, "media_not_available", "音频不再可用。") from None
    if len(content) != task.audio_size or hashlib.sha256(content).hexdigest() != task.audio_sha256.lower():
        raise ApiError(404, "media_not_available", "音频不再可用。")
    return Response(content, media_type="audio/wav", headers={"Cache-Control": "private, no-store"})


class WebStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def configure_runtime(app: FastAPI) -> None:
    from .listener_checks import router as listener_checks_router
    from .operations import operations_router
    from .pipeline import pipeline_router
    from .room_source_check import RoomSourceCheckLimiter, router as room_source_check_router
    from .runtime_reports import reports_router
    from .runtime_stream import stream_router
    from .start_readiness import start_readiness_router

    app.state.runtime_fixture = bool(app.state.settings.dev_mode and app.state.settings.fixture_source)
    app.state.runtime_source = SourceConfig.from_env()
    app.state.room_source_check_limiter = RoomSourceCheckLimiter()
    app.state.runtime_media = media_directory()
    app.state.invalidate_live_access = invalidate_live_access
    app.include_router(router, prefix="/api/v1/live")
    app.include_router(stream_router, prefix="/api/v1/live")
    app.include_router(reports_router, prefix="/api/v1/live")
    app.include_router(listener_checks_router, prefix="/api/v1/live")
    app.include_router(operations_router, prefix="/api/v1/live")
    app.include_router(pipeline_router, prefix="/api/v1/live")
    app.include_router(start_readiness_router, prefix="/api/v1/live")
    app.include_router(room_source_check_router, prefix="/api/v1/live")
    web = Path(__file__).resolve().parents[2] / "web-vue" / "dist"
    if not (web / "index.html").is_file():
        web = Path(__file__).resolve().parents[2] / "web"
    if (web / "index.html").is_file():
        app.mount("/", WebStaticFiles(directory=web, html=True), name="web")


def media_directory():
    return Path(os.getenv("ZBZS_MEDIA_DIR", Path(__file__).resolve().parents[1] / "data" / "media")).resolve()


def invalidate_live_access(db, workspace_id, user_id=None, auth_session_id=None, reason="access_revoked", valid_until=None,
                           *, room_key=None, device_id=None, mode=None):
    now = datetime.now(UTC)
    if workspace_id is None:
        return
    filters = [LiveSession.workspace_id == workspace_id, LiveSession.status.in_(("ready", *OCCUPIED))]
    if user_id is not None:
        filters.append(LiveSession.user_id == user_id)
    if auth_session_id is not None:
        filters.append(LiveSession.controller_session_id == auth_session_id)
    if room_key is not None:
        filters.append(LiveSession.platform_room_key == room_key)
    if device_id is not None:
        filters.append(LiveSession.device_id == device_id)
    if mode is not None:
        filters.append(LiveSession.mode == mode)
    rows = db.scalars(select(LiveSession).where(*filters).with_for_update())
    for row in rows:
        if valid_until and utc(valid_until) > now and (not row.lease_expires_at or utc(row.lease_expires_at) <= utc(valid_until)):
            continue
        if row.status == "stopping":
            finish_stop(row, now)
        else:
            request_scene_stop(db, row, now, reason=reason)
            incident(db, row, reason, now)
