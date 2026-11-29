"""Expose recent comment-to-play timings using persisted device evidence."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .comment_outcomes import scene_comment_outcomes
from .contracts import success
from .db import as_utc, get_read_snapshot, utc_now
from .models import Installation
from .narration_runtime import NARRATION_ORIGIN
from .operations import source_state
from .playback_latency import scene_reply_latency, valid_playing_receipt
from .playback_snapshot import playback_snapshot
from .runtime import session_for, stamp
from .runtime_models import CommentEvent, DeviceSignal, PlaybackReceipt, PlaybackTask
from .security import get_principal, require_android, require_merchant


pipeline_router = APIRouter()
TRACE_LIMIT = 5
ACK_STAGES = ("accepted", "playing", "completed")


def observed_stamp(value, now):
    return stamp(value) if value is not None and as_utc(value) <= now else None


def scene_receipts(scene, now):
    return (
        PlaybackTask.session_id == scene.id,
        PlaybackReceipt.device_id == func.coalesce(PlaybackTask.delivery_device_id, scene.device_id),
        PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
        PlaybackReceipt.received_at <= now,
    )


def trace_view(event, stage_receipts, now):
    accepted, playing, completed = (stage_receipts.get((event.task_id, stage)) for stage in ACK_STAGES)
    elapsed = as_utc(playing) - as_utc(event.received_at) if playing else None
    return {
        "event_id": event.event_id, "source_at": observed_stamp(event.source_at, now),
        "received_at": stamp(event.received_at), "decision": event.decision, "reason_code": event.reason_code,
        "task_id": event.task_id, "task_status": event.task_status, "queued_at": observed_stamp(event.queued_at, now),
        "generation_started_at": observed_stamp(event.generation_started_at, now),
        "audio_ready_at": observed_stamp(event.audio_ready_at, now), "dispatched_at": observed_stamp(event.dispatched_at, now),
        "accepted_at": stamp(accepted), "playing_at": stamp(playing), "completed_at": stamp(completed),
        "receive_to_play_ms": (elapsed // timedelta(milliseconds=1)
                               if elapsed is not None and elapsed >= timedelta(0) else None),
    }


def pipeline_snapshot(db, scene, *, now=None):
    now = utc_now() if now is None else now
    device = db.execute(select(Installation.revoked_at, DeviceSignal.seen_at, DeviceSignal.usb_ready,
                               DeviceSignal.is_fresh(now).label("fresh")).select_from(Installation).outerjoin(
        DeviceSignal, and_(DeviceSignal.device_id == Installation.id, DeviceSignal.workspace_id == Installation.workspace_id,
                           DeviceSignal.seen_at <= now),
    ).where(Installation.id == scene.device_id, Installation.workspace_id == scene.workspace_id)).one_or_none()
    device_state = "missing"
    if device and device.revoked_at is not None:
        device_state = "revoked"
    elif device and device.seen_at is not None:
        device_state = "online" if device.fresh else "stale"

    events = db.execute(select(
        CommentEvent.id.label("event_id"), CommentEvent.source_at, CommentEvent.received_at,
        CommentEvent.decision, CommentEvent.reason_code, PlaybackTask.id.label("task_id"),
        PlaybackTask.status.label("task_status"), PlaybackTask.created_at.label("queued_at"),
        PlaybackTask.generation_started_at, PlaybackTask.audio_ready_at, PlaybackTask.dispatched_at,
    ).outerjoin(PlaybackTask, and_(
        PlaybackTask.comment_id == CommentEvent.id, PlaybackTask.session_id == scene.id,
    )).where(
        CommentEvent.session_id == scene.id, CommentEvent.source != NARRATION_ORIGIN, CommentEvent.received_at <= now,
    ).order_by(CommentEvent.received_at.desc(), CommentEvent.id.desc()).limit(TRACE_LIMIT)).all()

    receipt_filters = scene_receipts(scene, now)
    last_receipt_at = db.scalar(select(func.max(PlaybackReceipt.received_at)).join(
        PlaybackTask, PlaybackTask.id == PlaybackReceipt.task_id,
    ).where(*receipt_filters))
    task_ids = [event.task_id for event in events if event.task_id is not None]
    stages = {}
    if task_ids:
        receipts = db.execute(
            select(PlaybackReceipt.task_id, PlaybackReceipt.status, func.min(PlaybackReceipt.received_at))
            .join(PlaybackTask, PlaybackTask.id == PlaybackReceipt.task_id)
            .join(CommentEvent, and_(CommentEvent.id == PlaybackTask.comment_id, CommentEvent.session_id == PlaybackTask.session_id))
            .where(*receipt_filters, PlaybackReceipt.task_id.in_(task_ids),
                   or_(PlaybackReceipt.status.in_(("accepted", "completed")), valid_playing_receipt()))
            .group_by(PlaybackReceipt.task_id, PlaybackReceipt.status)
        )
        stages = {(task_id, status): seen_at for task_id, status, seen_at in receipts}

    return {
        "as_of": stamp(now), "source_state": source_state(scene, now), "device_state": device_state,
        "usb_ready": bool(device_state == "online" and device.usb_ready),
        "last_device_at": stamp(device.seen_at) if device else None,
        "last_comment_at": stamp(events[0].received_at) if events else None, "last_receipt_at": stamp(last_receipt_at),
        "playback": playback_snapshot(db, scene, now),
        "reply_latency": scene_reply_latency(db, scene, now),
        "comment_outcomes": scene_comment_outcomes(db, scene, now),
        "traces": [trace_view(event, stages, now) for event in events],
    }


@pipeline_router.get("/app/sessions/{session_id}/diagnostics")
def session_diagnostics(session_id: str, request: Request, db: Session = Depends(get_read_snapshot)):
    actor = require_android(require_merchant(get_principal(request, db)))
    scene = session_for(db, actor, session_id)
    return success(request, pipeline_snapshot(db, scene), headers={"Cache-Control": "private, no-store"})
