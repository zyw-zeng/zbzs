from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from .accounts import REDACT_HEADERS, SHANGHAI, expiry_cutoff, merchant as merchant_account
from .contracts import ApiError, success
from .models import Entitlement, Installation, Membership, Room, User, Workspace
from .pipeline import pipeline_snapshot
from .playback_latency import playback_latency_report
from .runtime import Db, SIGNAL_TIMEOUT, recent_comments, session_view, stamp
from .runtime_contracts import DEVICE_TRANSFER_EVENT, report_window, utc
from .runtime_models import DeviceSignal, LiveIncident, LiveSession, PlaybackTask
from .security import Principal, require_admin, require_merchant

reports_router = APIRouter()
Admin = Annotated[Principal, Depends(require_admin)]
Merchant = Annotated[Principal, Depends(require_merchant)]
Report = Literal["summary", "trends", "sessions", "exceptions", "playback-latency"]


def report_rows(db, start, end, workspace_id, room_id):
    query = select(LiveSession).where(
        LiveSession.started_at >= start, LiveSession.started_at < end, LiveSession.mode == "attended",
    )
    if workspace_id is not None:
        query = query.where(LiveSession.workspace_id == workspace_id)
    if room_id is not None:
        query = query.where(LiveSession.room_id == room_id)
    return list(db.scalars(query.order_by(LiveSession.started_at.desc(), LiveSession.id.desc())))


def report_counts(db, ids):
    replies = dict(db.execute(select(PlaybackTask.session_id, func.count()).where(
        PlaybackTask.session_id.in_(ids), PlaybackTask.kind == "reply", PlaybackTask.status == "completed",
    ).group_by(PlaybackTask.session_id)).all())
    incidents = list(db.scalars(select(LiveIncident).where(
        LiveIncident.session_id.in_(ids), LiveIncident.code != DEVICE_TRANSFER_EVENT,
    ).order_by(LiveIncident.occurred_at)))
    return replies, incidents


def account_status_counts(db, now, user_id):
    enabled = Entitlement.disabled_at.is_(None)
    unexpired = Entitlement.valid_until > now
    renewal_cutoff = expiry_cutoff(now.astimezone(SHANGHAI).date() + timedelta(days=14))
    workspaces = select(Membership.user_id, func.min(Membership.workspace_id).label("workspace_id")).join(
        Entitlement, Entitlement.workspace_id == Membership.workspace_id,
    ).group_by(Membership.user_id)
    if user_id:
        workspaces = workspaces.where(Membership.user_id == user_id)
    # Match the workspace ordering used at login.
    scope = workspaces.subquery()
    count_accounts = func.count()
    query = select(
        count_accounts.filter(enabled, unexpired).label("active"),
        count_accounts.filter(enabled, unexpired, Entitlement.valid_until <= renewal_cutoff).label("due_soon"),
        count_accounts.filter(enabled, Entitlement.valid_until <= now).label("expired"),
        count_accounts.filter(Entitlement.disabled_at.is_not(None)).label("disabled"),
    ).select_from(User).join(scope, scope.c.user_id == User.id).join(
        Entitlement, Entitlement.workspace_id == scope.c.workspace_id,
    ).where(User.role == "merchant")
    return dict(db.execute(query).mappings().one())


def device_status(db, now, workspace_id):
    query = select(func.count(), func.count().filter(DeviceSignal.usb_ready.is_(True)),
                   func.max(DeviceSignal.seen_at)).select_from(DeviceSignal).join(
        Installation, Installation.id == DeviceSignal.device_id,
    ).where(Installation.revoked_at.is_(None), Installation.workspace_id == DeviceSignal.workspace_id,
            DeviceSignal.seen_at > now - SIGNAL_TIMEOUT, DeviceSignal.seen_at <= now)
    if workspace_id is not None:
        query = query.where(DeviceSignal.workspace_id == workspace_id)
    online, ready, latest = db.execute(query).one()
    return {"online_devices": online, "usb_ready_devices": ready,
            "latest_online_at": stamp(latest), "as_of": stamp(now)}


def report_result(db, report, days, workspace_id, room_id, cursor, limit, *, now=None):
    if days not in {7, 30}:
        raise ApiError(422, "invalid_report_days", "统计区间只能选择 7 天或 30 天。")
    now = now if now is not None else datetime.now(UTC)
    start, end = report_window(now, days)
    if report == "playback-latency":
        return {"as_of": stamp(now), "window_start": stamp(start), "window_end": stamp(end),
                **playback_latency_report(db, now, start, end, workspace_id, room_id)}
    sessions = report_rows(db, start, end, workspace_id, room_id)
    replies, incidents = report_counts(db, [row.id for row in sessions])
    fault_counts = Counter(item.session_id for item in incidents)
    if report == "summary":
        running = select(func.count()).select_from(LiveSession).where(
            LiveSession.status == "active", LiveSession.lease_expires_at > now,
        )
        if workspace_id is not None:
            running = running.where(LiveSession.workspace_id == workspace_id)
        if room_id is not None:
            running = running.where(LiveSession.room_id == room_id)
        return {"active_users": len({row.workspace_id for row in sessions}), "active_sessions": db.scalar(running),
                "session_count": len(sessions), "reply_count": sum(replies.values()),
                "incident_session_count": len(fault_counts), "incident_count": len(incidents),
                "online_devices": device_status(db, now, workspace_id)["online_devices"],
                "window_start": stamp(start), "window_end": stamp(end), "as_of": stamp(now)}
    if report == "exceptions":
        counts = Counter(item.code for item in incidents)
        return {"items": [{"code": code, "count": count} for code, count in sorted(counts.items())]}
    if report == "trends":
        zone = ZoneInfo("Asia/Shanghai")
        by_day = {}
        for offset in range(days):
            day = (start.astimezone(zone).date() + timedelta(days=offset)).isoformat()
            by_day[day] = {"day": day, "session_count": 0, "reply_count": 0, "incident_session_count": 0}
        for row in sessions:
            item = by_day[utc(row.started_at).astimezone(zone).date().isoformat()]
            item["session_count"] += 1
            item["reply_count"] += replies.get(row.id, 0)
            item["incident_session_count"] += int(row.id in fault_counts)
        return {"items": list(by_day.values())}
    start_index = 0
    if cursor:
        cursor_index = next((index for index, row in enumerate(sessions) if row.id == cursor), None)
        if cursor_index is None:
            raise ApiError(422, "invalid_cursor", "游标不适用于当前筛选。")
        start_index = cursor_index + 1
    items = sessions[start_index:start_index + limit]
    names = dict(db.execute(select(Workspace.id, Workspace.name).where(Workspace.id.in_({row.workspace_id for row in items}))).all())
    return {"items": [{**session_view(row), "workspace_name": names.get(row.workspace_id),
                       "reply_count": replies.get(row.id, 0), "incident_count": fault_counts[row.id]} for row in items],
            "next_cursor": items[-1].id if items and start_index + limit < len(sessions) else None}


@reports_router.get("/reports/device-status")
def merchant_device_status(request: Request, db: Db, actor: Merchant):
    return success(request, device_status(db, datetime.now(UTC), actor.workspace_id), headers=REDACT_HEADERS)


@reports_router.get("/reports/{report}")
def merchant_report(report: Report, request: Request, db: Db, actor: Merchant, range_days: int = 7,
                    room_id: str | None = None, cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    if room_id:
        room = db.get(Room, room_id)
        if not room or room.workspace_id != actor.workspace_id:
            raise ApiError(404, "room_not_found", "房间不存在。")
    result = report_result(db, report, range_days, actor.workspace_id, room_id, cursor, limit)
    headers = {"Cache-Control": "private, no-store"} if report == "playback-latency" else None
    return success(request, result, headers=headers)


@reports_router.get("/admin/analytics/{report}")
def admin_report(report: Report, request: Request, db: Db, actor: Admin, range_days: int = 7,
                 user_id: str | None = None, cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    workspace_id = None
    if user_id:
        _, workspace, _ = merchant_account(db, user_id)
        workspace_id = workspace.id
    now = datetime.now(UTC)
    result = report_result(db, report, range_days, workspace_id, None, cursor, limit, now=now)
    if report == "summary":
        result["account_status"] = account_status_counts(db, now, user_id)
    headers = {"Cache-Control": "private, no-store"} if report == "playback-latency" else None
    return success(request, result, headers=headers)


def report_detail(db, session_id, workspace_id):
    row = db.get(LiveSession, session_id)
    if not row or workspace_id is not None and row.workspace_id != workspace_id:
        raise ApiError(404, "session_not_found", "场次不存在。")
    replies, incidents = report_counts(db, [row.id])
    workspace = db.get(Workspace, row.workspace_id)
    narration_count = db.scalar(select(func.count()).select_from(PlaybackTask).where(
        PlaybackTask.session_id == row.id, PlaybackTask.kind == "narration", PlaybackTask.status == "completed",
    ))
    device_transfers = db.scalars(select(LiveIncident.occurred_at).where(
        LiveIncident.session_id == row.id, LiveIncident.code == DEVICE_TRANSFER_EVENT,
    ).order_by(LiveIncident.occurred_at, LiveIncident.id))
    detail = {**session_view(row), "workspace_name": workspace.name, "reply_count": replies.get(row.id, 0),
              "narration_count": narration_count,
              "pipeline": pipeline_snapshot(db, row),
              "device_transfers": [{"occurred_at": stamp(occurred_at)} for occurred_at in device_transfers],
              "incident_count": len(incidents), "incidents": [{"code": item.code, "occurred_at": stamp(item.occurred_at)} for item in incidents]}
    if workspace_id is not None:
        detail["comment_decisions"] = recent_comments(db, row.id, 20)
    return detail


@reports_router.get("/reports/sessions/{session_id}")
def merchant_detail(session_id: str, request: Request, db: Db, actor: Merchant):
    return success(request, report_detail(db, session_id, actor.workspace_id), headers={"Cache-Control": "private, no-store"})


@reports_router.get("/admin/analytics/sessions/{session_id}")
def admin_detail(session_id: str, request: Request, db: Db, actor: Admin):
    return success(request, report_detail(db, session_id, None), headers={"Cache-Control": "private, no-store"})
