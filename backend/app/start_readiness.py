"""Read-only Android checks before starting a live assistant session."""

from datetime import datetime
from types import SimpleNamespace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from .authorization_window import MAX_PLANNED_MINUTES, AuthorizationWindow, authorization_plan, authorization_window
from .contracts import ApiError, success
from .db import get_read_snapshot, utc_now
from .models import Installation, Room, get_active_room_grant
from .narration_runtime import default_voice_is_enabled, published_script
from .runtime import stamp, stop_can_expire
from .runtime_contracts import SIGNAL_TIMEOUT
from .runtime_models import DeviceSignal, LiveSession, occupied
from .security import Principal, get_principal, require_android, require_merchant
from .worker_health import fresh_worker_capabilities


start_readiness_router = APIRouter()
StartMode = Literal["shadow", "attended"]
ReadDb = Annotated[Session, Depends(get_read_snapshot)]
PRIVATE = {"Cache-Control": "private, no-store"}


def scoped_room(db: Session, actor: Principal, room_id: str) -> Room:
    room = None if "\0" in room_id else db.scalar(select(Room).where(
        Room.id == room_id, Room.workspace_id == actor.workspace_id,
    ))
    if room is None:
        raise ApiError(404, "room_or_device_not_found", "房间或设备不存在。")
    return room


def room_access(db: Session, room: Room, actor: Principal, mode: StartMode,
                now: datetime) -> tuple[str, AuthorizationWindow | None]:
    account_until = actor.valid_until
    if account_until is None or account_until <= now:
        return "missing", None
    grant = get_active_room_grant(db, room.workspace_id, room.room_key, room.platform, now=now)
    if grant is None:
        return "missing", None
    if mode == "attended" and not grant.allow_playback:
        return "playback_forbidden", None
    return "valid", authorization_window(account_until, grant.valid_until)


def plan_for_request(window: AuthorizationWindow | None, now: datetime, minutes: int) -> dict:
    try:
        return authorization_plan(window, now, minutes)
    except OverflowError:
        raise ApiError(422, "invalid_planned_minutes", "计划结束时间超出可用日期范围。") from None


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


def check_scene_scope(db: Session, actor: Principal, room: Room, mode: StartMode,
                      device_id: str | None, session_id: str) -> None:
    scene_id = None if device_id is None or "\0" in session_id else db.scalar(select(LiveSession.id).where(
        LiveSession.id == session_id, LiveSession.workspace_id == actor.workspace_id,
        LiveSession.user_id == actor.user_id, LiveSession.room_id == room.id,
        LiveSession.device_id == device_id, LiveSession.mode == mode,
        LiveSession.status.in_(("ready", "paused")),
    ))
    if scene_id is None:
        raise ApiError(404, "session_not_found", "场次不存在。")


def occupancy_check(db: Session, room_key: str, device_id: str | None,
                    session_id: str | None, now: datetime) -> str:
    slots = select(LiveSession).where(occupied, or_(
        LiveSession.platform_room_key == room_key, LiveSession.device_id == device_id,
    ))
    if session_id is not None:
        slots = slots.where(LiveSession.id != session_id)
    result = "available"
    for blocker in db.scalars(slots):
        if stop_can_expire(blocker, now):
            continue
        if blocker.platform_room_key == room_key:
            return "room_busy"
        result = "device_busy"
    return result


@start_readiness_router.get("/app/rooms/{room_id}/start-readiness")
def room_start_readiness(room_id: str, mode: StartMode, request: Request, db: ReadDb,
                         device_id: str | None = None, narration_enabled: bool = False,
                         planned_minutes: int | None = Query(None, ge=1, le=MAX_PLANNED_MINUTES),
                         session_id: str | None = Query(None, min_length=1, max_length=36)):
    actor = require_android(require_merchant(get_principal(request, db)))
    now = utc_now()
    room = scoped_room(db, actor, room_id)
    device = device_check(db, actor, mode, device_id, now)
    if session_id is not None:
        check_scene_scope(db, actor, room, mode, device_id, session_id)
    attended = mode == "attended"
    authorization, window = room_access(db, room, actor, mode, now)

    state = request.app.state
    fixture = state.runtime_fixture
    source = state.runtime_source
    checks = {
        "room_authorization": authorization,
        "source": "fixture" if fixture else "configured" if source is not None else "missing",
        "timestamp": "not_required", "worker": "not_required", "tts": "not_required", "voice": "not_required",
        "device": device, "narration": "not_requested", "occupancy": "not_checked",
    }
    if authorization == "valid" and device != "revoked":
        checks["occupancy"] = occupancy_check(db, room.room_key, device_id, session_id, now)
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

    result = {
        "room_id": room.id, "mode": mode, "as_of": stamp(now), "checks": checks,
        "authorization_window": window.to_dict() if window is not None else None,
    }
    if planned_minutes is not None:
        result["plan"] = plan_for_request(window, now, planned_minutes)
    return success(request, result, headers=PRIVATE)


@start_readiness_router.get("/rooms/{room_id}/authorization-plan")
def room_authorization_plan(room_id: str, mode: StartMode, request: Request, db: ReadDb,
                            planned_minutes: int = Query(..., ge=1, le=MAX_PLANNED_MINUTES)):
    actor = require_merchant(get_principal(request, db))
    now = utc_now()
    room = scoped_room(db, actor, room_id)
    _, window = room_access(db, room, actor, mode, now)
    return success(request, {
        "room_id": room.id, "mode": mode, "as_of": stamp(now),
        "authorization_window": window.to_dict() if window is not None else None,
        "plan": plan_for_request(window, now, planned_minutes),
    }, headers=PRIVATE)
