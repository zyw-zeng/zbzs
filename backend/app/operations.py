"""Admin snapshot of the live comment, synthesis, and device pipeline."""

from datetime import timedelta
from heapq import nsmallest
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, func, select

from .contracts import success
from .db import as_utc, utc_now
from .models import Installation, Workspace
from .ops_alert_config import delivery_status, load_renewal_time
from .ops_alert_state import count_due_renewals, delivery_snapshot
from .playback_latency import recent_slow_replies
from .playback_snapshot import current_playback_rows, eligible_playback
from .runtime import Db, OCCUPIED, SIGNAL_TIMEOUT, stamp
from .runtime_contracts import AUDIO_FOCUS_INTERRUPTION_CODES, WAITING_TASKS, safe_status_reason_code
from .runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackReceipt, PlaybackTask, RuntimeWorker
from .security import Principal, require_admin
from .worker_health import WORKER_STALE_AFTER, fresh_worker_capabilities


operations_router = APIRouter()
Admin = Annotated[Principal, Depends(require_admin)]
ALERT_LIMITS = {
    "queue_wait_seconds": 3, "queue_waiting_replies": 4, "reply_latency_ms": 6000,
    "lease_incidents": 3, "window_minutes": 15,
}
ALERT_SCENE_LIMIT = 5
FAULT_WINDOW = timedelta(minutes=ALERT_LIMITS["window_minutes"])
LEASE_ALERT_CODES = ("source_lease_expired", "lease_expired", "device_heartbeat_timeout")
FAULT_GROUPS = {
    "source_faults": (
        "source_lease_expired", "source_disconnected", "source_unavailable", "source_offline", "source_ended",
        "source_account_no_room", "source_not_found", "source_unknown", "platform_session_changed",
    ),
    "tts_faults": (
        "voice_unavailable", "tts_unconfigured", "tts_timeout", "tts_quota_unavailable", "tts_http_error", "tts_transport_error",
        "tts_provider_error", "tts_invalid_input", "tts_invalid_response", "tts_invalid_audio",
        "tts_response_too_large", "tts_audio_too_long", "audio_storage_error", "audio_missing", "narration_audio_too_long",
    ),
    "device_faults": (
        "device_disconnected", "device_route_unavailable", "device_heartbeat_timeout", "device_reconnected",
        "usb_unavailable", "device_playback_failed", "lease_expired", *AUDIO_FOCUS_INTERRUPTION_CODES,
    ),
}
FAULT_CODES = tuple(code for codes in FAULT_GROUPS.values() for code in codes)
UNREVOKED_SIGNAL_INSTALLATION = and_(
    Installation.id == DeviceSignal.device_id, Installation.workspace_id == DeviceSignal.workspace_id,
    Installation.revoked_at.is_(None),
)


def worker_snapshot(db, now):
    workers = db.scalars(select(RuntimeWorker).order_by(
        RuntimeWorker.stopped_at.is_not(None), RuntimeWorker.seen_at.desc(), RuntimeWorker.id,
    ).limit(100))
    return [{
        "id": worker.id, "started_at": stamp(worker.started_at), "seen_at": stamp(worker.seen_at),
        "stopped_at": stamp(worker.stopped_at),
        "status": ("stopped" if worker.stopped_at else
                   "online" if now - WORKER_STALE_AFTER < as_utc(worker.seen_at) <= now else "stale"),
        "tts_configured": worker.tts_configured, "model_configured": worker.model_configured,
    } for worker in workers]


def matching_tasks(now):
    return and_(PlaybackTask.generation == LiveSession.generation, PlaybackTask.expires_at > now)


def recent_faults(now, codes=FAULT_CODES):
    return and_(LiveIncident.code.in_(codes), LiveIncident.occurred_at > now - FAULT_WINDOW,
                LiveIncident.occurred_at <= now)


def summary_snapshot(db, now, fault_alerts):
    active = select(func.count()).select_from(LiveSession).where(LiveSession.status == "active")
    devices = select(func.count()).select_from(DeviceSignal).join(Installation, UNREVOKED_SIGNAL_INSTALLATION).where(
        DeviceSignal.seen_at > now - SIGNAL_TIMEOUT, DeviceSignal.seen_at <= now,
    )
    waiting = select(func.count()).select_from(PlaybackTask).join(LiveSession, LiveSession.id == PlaybackTask.session_id).where(
        LiveSession.status == "active", matching_tasks(now), PlaybackTask.status.in_(WAITING_TASKS),
    )
    active_count, device_count, waiting_count = db.execute(select(
        active.scalar_subquery(), devices.scalar_subquery(), waiting.scalar_subquery(),
    )).one()
    return {
        "active_sessions": active_count, "online_devices": device_count, "queue_waiting": waiting_count,
        **{code: alert["count"] if alert else 0 for code, alert in fault_alerts.items()},
    }


def scene_tasks(db, ids, now):
    rows = db.execute(select(PlaybackTask.session_id, func.count().label("pending"),
                             func.min(PlaybackTask.created_at).label("oldest"))
                      .join(LiveSession, LiveSession.id == PlaybackTask.session_id)
                      .where(PlaybackTask.session_id.in_(ids), matching_tasks(now), PlaybackTask.status.in_(WAITING_TASKS))
                      .group_by(PlaybackTask.session_id))
    return {row.session_id: row for row in rows}


def scene_faults(db, ids, now):
    ranked = select(
        LiveIncident.session_id, LiveIncident.code, LiveIncident.occurred_at,
        func.row_number().over(partition_by=LiveIncident.session_id,
                               order_by=(LiveIncident.occurred_at.desc(), LiveIncident.id.desc())).label("rank"),
    ).where(LiveIncident.session_id.in_(ids), recent_faults(now)).subquery()
    return {row.session_id: row for row in db.execute(select(ranked).where(ranked.c.rank == 1))}


def reply_queues(db, now):
    rows = db.execute(
        select(PlaybackTask.session_id, func.count(), func.min(PlaybackTask.created_at))
        .join(LiveSession, LiveSession.id == PlaybackTask.session_id)
        .where(
            LiveSession.status == "active", LiveSession.source == "douyinlive", LiveSession.mode == "attended",
            matching_tasks(now), PlaybackTask.kind == "reply", PlaybackTask.status.in_(WAITING_TASKS),
            PlaybackTask.created_at <= now,
        )
        .group_by(PlaybackTask.session_id)
    )
    return {scene_id: (waiting, as_utc(oldest)) for scene_id, waiting, oldest in rows}


def lease_flapping_scenes(db, now, since):
    rows = db.execute(
        select(LiveIncident.session_id, func.count(), func.max(LiveIncident.occurred_at))
        .join(LiveSession, LiveSession.id == LiveIncident.session_id)
        .where(
            LiveSession.source == "douyinlive", LiveSession.mode == "attended",
            LiveIncident.code.in_(LEASE_ALERT_CODES), LiveIncident.occurred_at > since, LiveIncident.occurred_at <= now,
        )
        .group_by(LiveIncident.session_id)
        .having(func.count() >= ALERT_LIMITS["lease_incidents"])
    )
    return {scene_id: (count, as_utc(latest)) for scene_id, count, latest in rows}


def operational_alerts(db, now):
    queues = reply_queues(db, now)
    wait_cutoff = now - timedelta(seconds=ALERT_LIMITS["queue_wait_seconds"])
    backlogged = {scene_id: (waiting, oldest) for scene_id, (waiting, oldest) in queues.items()
                  if waiting >= ALERT_LIMITS["queue_waiting_replies"] or oldest <= wait_cutoff}
    since = now - FAULT_WINDOW
    slow_replies = recent_slow_replies(db, now, since, ALERT_LIMITS["reply_latency_ms"])
    flapping = lease_flapping_scenes(db, now, since)
    return queues, (
        ("reply_queue_backlog", len(backlogged), backlogged),
        ("reply_latency_over_budget", sum(count for count, _ in slow_replies.values()), slow_replies),
        ("lease_flapping", len(flapping), flapping),
    )


def alert_details(db, now, findings):
    previews = []
    scene_ids = set()
    for code, total, evidence in findings:
        if not total:
            continue
        oldest_first = code == "reply_queue_backlog"
        picks = nsmallest(
            ALERT_SCENE_LIMIT, evidence.items(),
            key=lambda item: (item[1][1] - now if oldest_first else now - item[1][1], item[0]),
        )
        previews.append((code, total, len(evidence), picks))
        scene_ids.update(scene_id for scene_id, _ in picks)
    if not scene_ids:
        return []

    metadata = {row["id"]: row for row in db.execute(
        select(LiveSession.id, Workspace.name.label("workspace_name"), LiveSession.room_label, LiveSession.status)
        .join(Workspace, Workspace.id == LiveSession.workspace_id)
        .where(LiveSession.id.in_(scene_ids))
    ).mappings()}
    return [{
        "code": code, "severity": "warning", "count": total, "scene_count": scene_count,
        "scenes": [{**metadata[scene_id], "count": count, "observed_at": stamp(observed_at)}
                   for scene_id, (count, observed_at) in picks if scene_id in metadata],
    } for code, total, scene_count, picks in previews]


def fault_alert(db, now, group):
    ranked = select(
        LiveIncident.session_id, LiveIncident.code, LiveIncident.occurred_at,
        func.count().over(partition_by=LiveIncident.session_id).label("incidents"),
        func.row_number().over(partition_by=LiveIncident.session_id,
                               order_by=(LiveIncident.occurred_at.desc(), LiveIncident.id.desc())).label("rank"),
    ).where(recent_faults(now, FAULT_GROUPS[group])).subquery()
    latest = db.execute(select(
        LiveSession.id, Workspace.name.label("workspace_name"), LiveSession.room_label, LiveSession.status,
        ranked.c.code, ranked.c.occurred_at, ranked.c.incidents,
        func.count().over().label("scene_count"), func.sum(ranked.c.incidents).over().label("total_count"),
    ).select_from(ranked).join(LiveSession, LiveSession.id == ranked.c.session_id)
        .join(Workspace, Workspace.id == LiveSession.workspace_id)
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.occurred_at.desc(), LiveSession.id)
        .limit(ALERT_SCENE_LIMIT)).all()
    if not latest:
        return None
    return {
        "code": group, "severity": "warning", "count": int(latest[0].total_count),
        "scene_count": latest[0].scene_count,
        "scenes": [{"id": row.id, "workspace_name": row.workspace_name, "room_label": row.room_label,
                    "status": row.status, "count": row.incidents, "observed_at": stamp(row.occurred_at),
                    "last_fault_code": row.code} for row in latest],
    }


def source_state(row, now):
    if row.status not in ("starting", "active"):
        return "inactive"
    if row.source == "fixture":
        return "fixture"
    if row.source_expires_at is None or as_utc(row.source_expires_at) <= now:
        return "expired"
    if row.status == "starting":
        return "starting"
    return "connected" if row.source_owner and row.platform_session_id else "expired"


def session_snapshot(db, now, limit, queues, operational_findings):
    ordering = (LiveSession.created_at.desc(), LiveSession.id.desc())
    visible = select(LiveSession.id).where(LiveSession.status.in_(OCCUPIED)).order_by(*ordering).limit(limit).cte("visible_scenes")
    scope = eligible_playback(now).join(visible, visible.c.id == LiveSession.id).cte("playback_scope")
    playback = current_playback_rows(scope, now).subquery()
    rows = db.execute(select(
        LiveSession, Workspace.name, DeviceSignal.seen_at, DeviceSignal.usb_ready,
        Installation.id.is_not(None), Installation.revoked_at,
        playback.c.scene_id.is_not(None), playback.c.kind, playback.c.status,
    ).select_from(visible).join(LiveSession, LiveSession.id == visible.c.id)
        .join(Workspace, Workspace.id == LiveSession.workspace_id)
        .outerjoin(DeviceSignal, and_(DeviceSignal.device_id == LiveSession.device_id,
                                     DeviceSignal.workspace_id == LiveSession.workspace_id))
        .outerjoin(Installation, and_(Installation.id == LiveSession.device_id,
                                     Installation.workspace_id == LiveSession.workspace_id))
        .outerjoin(playback, playback.c.scene_id == LiveSession.id).order_by(*ordering)).all()
    if not rows:
        return []
    ids = [row[0].id for row in rows]
    comments = dict(db.execute(select(CommentEvent.session_id, func.max(CommentEvent.received_at))
                               .where(CommentEvent.session_id.in_(ids), CommentEvent.source.in_(("douyinlive", "fixture")),
                                      CommentEvent.received_at <= now).group_by(CommentEvent.session_id)).all())
    receipts = dict(db.execute(select(PlaybackTask.session_id, func.max(PlaybackReceipt.received_at))
                               .join(PlaybackReceipt, PlaybackReceipt.task_id == PlaybackTask.id)
                               .where(PlaybackTask.session_id.in_(ids), PlaybackReceipt.received_at <= now)
                               .group_by(PlaybackTask.session_id)).all())
    tasks = scene_tasks(db, ids, now)
    faults = scene_faults(db, ids, now)

    result = []
    second = timedelta(seconds=1)
    for row, workspace_name, seen_at, usb_ready, installed, revoked_at, available, current_kind, current_status in rows:
        seen = as_utc(seen_at) if seen_at is not None else None
        if revoked_at is not None:
            device_state = "revoked"
        elif seen is None:
            device_state = "missing"
        else:
            device_state = "online" if installed and now - SIGNAL_TIMEOUT < seen <= now else "stale"
        task = tasks.get(row.id)
        fault = faults.get(row.id)
        waiting, oldest = queues.get(row.id, (0, None))
        result.append({
            "id": row.id, "workspace_name": workspace_name, "room_label": row.room_label,
            "status": row.status, "mode": row.mode, "source": row.source, "source_state": source_state(row, now),
            "status_reason_code": safe_status_reason_code(row.status_reason_code),
            "last_comment_at": stamp(comments.get(row.id)), "source_lease_expires_at": stamp(row.source_expires_at),
            "device_state": device_state, "device_seen_at": stamp(seen_at),
            "usb_ready": bool(device_state == "online" and usb_ready), "lease_expires_at": stamp(row.lease_expires_at),
            "playback_available": available, "lease_holder_code": row.device_id[-8:] if available else None,
            "pending_tasks": task.pending if task else 0,
            "oldest_task_age_seconds": (max(0, int((now - as_utc(task.oldest)).total_seconds()))
                                        if task and task.oldest else None),
            "last_receipt_at": stamp(receipts.get(row.id)), "last_fault_code": fault.code if fault else None,
            "last_fault_at": stamp(fault.occurred_at) if fault else None,
            "current_task_kind": current_kind, "current_task_status": current_status,
            "alert_codes": [code for code, _, scene_ids in operational_findings if row.id in scene_ids],
            "reply_queue_waiting": waiting, "oldest_reply_wait_seconds": (now - oldest) // second if oldest is not None else None,
        })
    return result


@operations_router.get("/admin/operations")
def admin_operations(request: Request, db: Db, _actor: Admin, limit: int = Query(30, ge=1, le=100)):
    now = utc_now()
    state = request.app.state
    source_mode = "fixture" if state.runtime_fixture else "configured" if state.runtime_source else "disabled"
    workers = worker_snapshot(db, now)
    fault_alerts = {group: fault_alert(db, now, group) for group in FAULT_GROUPS}
    summary = summary_snapshot(db, now, fault_alerts)
    alerts = []
    if source_mode == "configured" and not fresh_worker_capabilities(db, now)[0]:
        alerts.append({"code": "worker_not_online", "severity": "error", "count": 1})
    alerts.extend(alert for alert in fault_alerts.values() if alert is not None)
    queues, findings = operational_alerts(db, now)
    alerts.extend(alert_details(db, now, findings))
    include_operations = source_mode == "configured"
    try:
        renewal_time = load_renewal_time()
        renewal_status = "scheduled" if renewal_time is not None else "disabled"
    except ValueError:
        renewal_time = None
        renewal_status = "invalid"
    include_renewals = renewal_time is not None
    notification_status = delivery_status(dev_mode=state.settings.dev_mode, source_configured=include_operations,
                                          renewals_configured=include_renewals)
    return success(request, {
        "as_of": stamp(now), "source_mode": source_mode, "workers": workers, "summary": summary,
        "sessions": session_snapshot(db, now, limit, queues, findings), "alerts": alerts, "alert_limits": ALERT_LIMITS,
        "notification_delivery": delivery_snapshot(db, now, status=notification_status,
                                                  include_operations=include_operations, include_renewals=include_renewals),
        "renewal_reminders": {
            "status": renewal_status, "time": renewal_time.isoformat(timespec="minutes") if include_renewals else None,
            "due_soon": count_due_renewals(db, now),
        },
    }, headers={"Cache-Control": "private, no-store"})
