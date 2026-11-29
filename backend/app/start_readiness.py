"""Read-only Android checks before starting a live assistant session."""

from datetime import datetime
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Request
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from .contracts import ApiError, success
from .db import utc_now
from .models import Installation, Room, VoiceProfile, WorkspaceSettings, get_active_room_grant
from .narration_runtime import published_script
from .runtime import Android, Db, stamp
from .runtime_contracts import SIGNAL_TIMEOUT
from .runtime_models import DeviceSignal
from .security import Principal
from .worker_health import fresh_worker_capabilities


start_readiness_router = APIRouter()
StartMode = Literal["shadow", "attended"]


def device_check(db: Session, actor: Principal, mode: StartMode, device_id: str | None, now: datetime) -> str:
    attended = mode == "attended"
    if device_id is None:
        return "unregistered" if attended else "not_required"

    query = (
        select(Installation.revoked_at, DeviceSignal.usb_ready)
        .select_from(Installation)
        .outerjoin(DeviceSignal, and_(
            DeviceSignal.device_id == Installation.id, DeviceSignal.workspace_id == Installation.workspace_id,
            DeviceSignal.seen_at > now - SIGNAL_TIMEOUT, DeviceSignal.seen_at <= now,
        ))
        .where(Installation.id == device_id, Installation.workspace_id == actor.workspace_id,
               Installation.user_id == actor.user_id)
    )
    row = db.execute(query).one_or_none()
    if row is None:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    revoked_at, usb_ready = row
    if revoked_at is not None:
        return "revoked"
    if not attended:
        return "not_required"
    if usb_ready is None:
        return "offline"
    return "usb_ready" if usb_ready else "usb_unready"


def default_voice_is_enabled(db: Session, workspace_id: str) -> bool:
    return db.scalar(
        select(VoiceProfile.id)
        .join(WorkspaceSettings, and_(
            WorkspaceSettings.voice_profile_id == VoiceProfile.id,
            WorkspaceSettings.workspace_id == VoiceProfile.workspace_id,
        ))
        .where(VoiceProfile.workspace_id == workspace_id, VoiceProfile.enabled.is_(True))
    ) is not None


@start_readiness_router.get("/app/rooms/{room_id}/start-readiness")
def room_start_readiness(room_id: str, mode: StartMode, request: Request, db: Db, actor: Android,
                         device_id: str | None = None, narration_enabled: bool = False):
    now = utc_now()
    room = db.scalar(select(Room).where(Room.id == room_id, Room.workspace_id == actor.workspace_id))
    if room is None:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")

    device = device_check(db, actor, mode, device_id, now)
    attended = mode == "attended"
    grant = get_active_room_grant(db, room.workspace_id, room.room_key, room.platform, now=now)
    authorization = "missing"
    if grant is not None:
        authorization = "playback_forbidden" if attended and not grant.allow_playback else "valid"

    state = request.app.state
    fixture = state.runtime_fixture
    source = state.runtime_source
    checks = {
        "room_authorization": authorization,
        "source": "fixture" if fixture else "configured" if source is not None else "missing",
        "timestamp": "not_required", "worker": "not_required", "tts": "not_required", "voice": "not_required",
        "device": device, "narration": "not_requested",
    }
    if not fixture:
        worker_online, tts_configured = fresh_worker_capabilities(db, now)
        checks["worker"] = "online" if worker_online else "offline"
        if attended:
            checks["timestamp"] = "configured" if source and source.timestamp_unit else "missing"
            checks["tts"] = "configured" if tts_configured else "not_configured"
    if attended and (not fixture or narration_enabled):
        checks["voice"] = "ready" if default_voice_is_enabled(db, room.workspace_id) else "missing"
    if attended and narration_enabled:
        scope = SimpleNamespace(workspace_id=room.workspace_id, room_id=room.id)
        checks["narration"] = "ready" if published_script(db, scope) is not None else "missing"

    return success(request, {"room_id": room.id, "mode": mode, "as_of": stamp(now), "checks": checks},
                   headers={"Cache-Control": "private, no-store"})
