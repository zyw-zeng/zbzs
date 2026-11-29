"""Current playback metadata from one authorized session-generation snapshot."""

from datetime import datetime

from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.orm import Session

from .models import AuthSession, Entitlement, Installation, RoomGrant, active_room_grant_filter
from .runtime_contracts import IN_FLIGHT_TASKS, RECEIPT_STATUSES, SIGNAL_TIMEOUT, WAITING_TASKS, utc
from .runtime_models import DeviceSignal, LiveSession, PlaybackReceipt, PlaybackTask


def playback_snapshot(db: Session, scene: LiveSession, now: datetime) -> dict:
    snapshot = {
        "as_of": utc(now).isoformat(), "available": False, "pending_tasks": 0,
        "current_task_kind": None, "current_task_status": None,
        "last_receipt_status": None, "last_receipt_at": None,
    }
    scope = select(LiveSession.id, LiveSession.device_id, LiveSession.generation).join(Installation, and_(
        Installation.id == LiveSession.device_id, Installation.workspace_id == LiveSession.workspace_id,
        Installation.user_id == LiveSession.user_id,
    )).join(DeviceSignal, and_(DeviceSignal.device_id == LiveSession.device_id,
                               DeviceSignal.workspace_id == LiveSession.workspace_id)).join(
        Entitlement, Entitlement.workspace_id == LiveSession.workspace_id,
    ).join(AuthSession, and_(AuthSession.id == LiveSession.controller_session_id, AuthSession.user_id == LiveSession.user_id,
                             AuthSession.workspace_id == LiveSession.workspace_id)).join(RoomGrant, and_(
        RoomGrant.workspace_id == LiveSession.workspace_id, RoomGrant.room_key == LiveSession.platform_room_key,
        RoomGrant.platform == "douyin",
    )).where(
        LiveSession.id == scene.id, LiveSession.workspace_id == scene.workspace_id,
        LiveSession.device_id == scene.device_id, LiveSession.generation == scene.generation,
        LiveSession.status == "active", LiveSession.mode == "attended",
        LiveSession.lease_id.is_not(None), LiveSession.lease_expires_at > now,
        or_(LiveSession.source == "fixture", and_(
            LiveSession.source == "douyinlive", LiveSession.source_expires_at > now,
            LiveSession.source_owner.is_not(None), LiveSession.platform_session_id.is_not(None),
        )),
        Installation.revoked_at.is_(None), DeviceSignal.usb_ready.is_(True),
        DeviceSignal.seen_at > now - SIGNAL_TIMEOUT, DeviceSignal.seen_at <= now,
        Entitlement.disabled_at.is_(None), Entitlement.valid_until > now,
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now,
        active_room_grant_filter(now), RoomGrant.allow_playback.is_(True),
    ).cte("playback_scope")

    def scoped_tasks(*columns):
        return select(*columns).select_from(PlaybackTask).join(scope, and_(
            PlaybackTask.session_id == scope.c.id, PlaybackTask.generation == scope.c.generation,
        )).where(PlaybackTask.kind.in_(("reply", "narration")), PlaybackTask.created_at <= now)

    pending = scoped_tasks(func.count()).where(
        PlaybackTask.status.in_(WAITING_TASKS), PlaybackTask.expires_at > now,
    ).scalar_subquery()
    current = scoped_tasks(PlaybackTask.kind, PlaybackTask.status).where(
        PlaybackTask.status.in_(IN_FLIGHT_TASKS), PlaybackTask.expires_at > now,
    ).order_by(func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at), PlaybackTask.id).limit(1).subquery()
    receipt = scoped_tasks(PlaybackReceipt.status, PlaybackReceipt.received_at).join(PlaybackReceipt, and_(
        PlaybackReceipt.task_id == PlaybackTask.id, PlaybackReceipt.device_id == scope.c.device_id,
    )).where(
        PlaybackReceipt.status.in_(RECEIPT_STATUSES), PlaybackReceipt.received_at <= now,
        PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
    ).order_by(PlaybackReceipt.received_at.desc(), PlaybackReceipt.ack_seq.desc(), PlaybackReceipt.event_id.desc()).limit(1).subquery()

    # A single statement avoids mixing facts from different generations on read-only report requests.
    row = db.execute(select(pending, current.c.kind, current.c.status, receipt.c.status, receipt.c.received_at)
                     .select_from(scope).outerjoin(current, true()).outerjoin(receipt, true())).one_or_none()
    if row is not None:
        waiting, kind, status, receipt_status, received_at = row
        snapshot.update(available=True, pending_tasks=waiting, current_task_kind=kind, current_task_status=status,
                        last_receipt_status=receipt_status, last_receipt_at=utc(received_at).isoformat() if received_at else None)
    return snapshot
