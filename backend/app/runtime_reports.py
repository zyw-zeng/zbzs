from collections import Counter
from datetime import UTC, datetime, timedelta
from itertools import groupby
from typing import Annotated, Literal

import jwt
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .accounts import REDACT_HEADERS, SHANGHAI, canonical_entitled_workspaces, due_soon_filter, merchant as merchant_account
from .comment_outcomes import comment_outcomes
from .contracts import ApiError, success
from .db import get_read_snapshot
from .models import Entitlement, Installation, Room, User, Workspace
from .pipeline import pipeline_snapshot
from .playback_latency import has_device_completion, playback_latency_report
from .runtime import Db, SIGNAL_TIMEOUT, recent_comments, session_view, stamp
from .runtime_contracts import DEVICE_TRANSFER_EVENT, report_window, safe_status_reason_code, utc
from .runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackTask
from .security import Principal, get_principal, require_admin, require_merchant

reports_router = APIRouter()
Admin = Annotated[Principal, Depends(require_admin)]
Merchant = Annotated[Principal, Depends(require_merchant)]
Snapshot = Annotated[Session, Depends(get_read_snapshot)]
Report = Literal["summary", "trends", "sessions", "exceptions", "playback-latency"]
ReportSource = Literal["douyinlive", "fixture"]
DASHBOARD_CURSOR_ISSUER = "zbzs-report-dashboard"
DIAGNOSTIC_CURSOR_ISSUER = "zbzs-report-diagnostic-sessions"
EXCEPTION_SNAPSHOT_ISSUER = "zbzs-report-exception-snapshot"
EXCEPTION_CURSOR_ISSUER = "zbzs-report-exception-events"
COMMENT_REVIEW_CURSOR_ISSUER = "zbzs-report-comment-review"
PRIVATE_REPORT_HEADERS = {"Cache-Control": "private, no-store"}


def report_scene_owner(workspace_id, user_id):
    if user_id:
        return LiveSession.user_id == user_id
    if workspace_id is not None:
        return LiveSession.workspace_id == workspace_id
    return None


def filter_scenes(query, workspace_id, room_id, source, *, user_id=None):
    owner = report_scene_owner(workspace_id, user_id)
    if owner is not None:
        query = query.where(owner)
    if room_id is not None:
        query = query.where(LiveSession.room_id == room_id)
    if source is not None:
        query = query.where(LiveSession.source == source)
    return query


def report_rows(db, start, end, workspace_id, room_id, source, *, user_id=None):
    query = select(LiveSession).where(
        LiveSession.started_at >= start, LiveSession.started_at < end, LiveSession.mode == "attended",
    )
    query = filter_scenes(query, workspace_id, room_id, source, user_id=user_id)
    return list(db.scalars(query.order_by(LiveSession.started_at.desc(), LiveSession.id.desc())))


def report_counts(db, ids, as_of, *, kinds=("reply",)):
    completion_query = select(PlaybackTask.session_id, PlaybackTask.kind, func.count()).join(
        LiveSession, LiveSession.id == PlaybackTask.session_id,
    ).where(PlaybackTask.session_id.in_(ids), PlaybackTask.kind.in_(kinds), has_device_completion(as_of)).group_by(
        PlaybackTask.session_id, PlaybackTask.kind,
    )
    completions = {(scene_id, kind): count for scene_id, kind, count in db.execute(completion_query)}
    incidents = list(db.scalars(select(LiveIncident).where(
        LiveIncident.session_id.in_(ids), LiveIncident.code != DEVICE_TRANSFER_EVENT,
    ).order_by(LiveIncident.occurred_at)))
    return completions, incidents


def account_status_counts(db, now, user_id):
    enabled = Entitlement.disabled_at.is_(None)
    unexpired = Entitlement.valid_until > now
    scope = canonical_entitled_workspaces(user_id or None)
    count_accounts = func.count()
    query = select(
        count_accounts.filter(enabled, unexpired).label("active"),
        count_accounts.filter(due_soon_filter(now)).label("due_soon"),
        count_accounts.filter(enabled, Entitlement.valid_until <= now).label("expired"),
        count_accounts.filter(Entitlement.disabled_at.is_not(None)).label("disabled"),
    ).select_from(User).join(scope, scope.c.user_id == User.id).join(
        Entitlement, Entitlement.workspace_id == scope.c.workspace_id,
    ).where(User.role == "merchant")
    return dict(db.execute(query).mappings().one())


def scene_merchant_fields(db, scenes):
    user_ids = {scene.user_id for scene in scenes}
    if not user_ids:
        return {}
    scopes = canonical_entitled_workspaces()
    accounts = {
        user_id: (username, managed_workspace)
        for user_id, username, managed_workspace in db.execute(
            select(User.id, User.username, scopes.c.workspace_id)
            .outerjoin(scopes, scopes.c.user_id == User.id)
            .where(User.id.in_(user_ids), User.role == "merchant")
        )
    }
    result = {}
    for scene in scenes:
        username, managed_workspace = accounts.get(scene.user_id, (None, None))
        result[scene.id] = {
            "merchant_user_id": scene.user_id if managed_workspace == scene.workspace_id else None,
            "merchant_username": username,
        }
    return result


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


def validated_report_window(now, days):
    if days not in {7, 30}:
        raise ApiError(422, "invalid_report_days", "统计区间只能选择 7 天或 30 天。")
    return report_window(now, days)


def running_sessions(db, now, workspace_id, room_id, source, *, user_id=None):
    query = select(func.count()).select_from(LiveSession).where(
        LiveSession.status == "active", LiveSession.lease_expires_at > now,
    )
    return db.scalar(filter_scenes(query, workspace_id, room_id, source, user_id=user_id))


def trend_days(start, days):
    first = start.astimezone(SHANGHAI).date()
    dates = ((first + timedelta(days=offset)).isoformat() for offset in range(days))
    return {day: {"day": day, "session_count": 0, "reply_count": 0, "incident_session_count": 0} for day in dates}


def report_result(db, report, days, workspace_id, room_id, cursor, limit, *, now=None, source=None, admin=False,
                  user_id=None):
    now = now if now is not None else datetime.now(UTC)
    start, end = validated_report_window(now, days)
    if report == "playback-latency":
        return {"as_of": stamp(now), "window_start": stamp(start), "window_end": stamp(end),
                **playback_latency_report(db, now, start, end, workspace_id, room_id, source=source,
                                          scene_owner=report_scene_owner(workspace_id, user_id))}
    sessions = report_rows(db, start, end, workspace_id, room_id, source, user_id=user_id)
    completions, incidents = report_counts(db, [row.id for row in sessions], now)
    fault_counts = Counter(item.session_id for item in incidents)
    if report == "summary":
        return {"active_users": len({row.user_id for row in sessions if row.user_id is not None}),
                "active_sessions": running_sessions(db, now, workspace_id, room_id, source, user_id=user_id),
                "session_count": len(sessions), "reply_count": sum(completions.values()),
                "incident_session_count": len(fault_counts), "incident_count": len(incidents),
                "online_devices": device_status(db, now, workspace_id)["online_devices"],
                "window_start": stamp(start), "window_end": stamp(end), "as_of": stamp(now)}
    if report == "exceptions":
        counts = Counter(item.code for item in incidents)
        return {"items": [{"code": code, "count": count} for code, count in sorted(counts.items())]}
    if report == "trends":
        by_day = trend_days(start, days)
        for row in sessions:
            item = by_day[utc(row.started_at).astimezone(SHANGHAI).date().isoformat()]
            item["session_count"] += 1
            item["reply_count"] += completions.get((row.id, "reply"), 0)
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
    merchants = scene_merchant_fields(db, items) if admin else {}
    return {"items": [{**session_view(row), "workspace_name": names.get(row.workspace_id),
                       **merchants.get(row.id, {}),
                       "reply_count": completions.get((row.id, "reply"), 0), "incident_count": fault_counts[row.id]} for row in items],
            "next_cursor": items[-1].id if items and start_index + limit < len(sessions) else None}


def decode_report_cursor(cursor, scope, signing_key, *, issuer=DASHBOARD_CURSOR_ISSUER, order_field="started_at"):
    try:
        claims = jwt.decode(cursor, signing_key, algorithms=["HS256"], issuer=issuer,
                            options={"require": ["iss", "scope", "as_of", order_field, "id"]})
        if claims["scope"] == scope:
            return datetime.fromisoformat(claims["as_of"]), datetime.fromisoformat(claims[order_field]), claims["id"]
    except (jwt.InvalidTokenError, ValueError, TypeError):
        pass
    raise ApiError(422, "invalid_cursor", "游标不适用于当前筛选。")


def encode_report_cursor(scope, signing_key, as_of, order_date, record_id, *, issuer=DASHBOARD_CURSOR_ISSUER,
                         order_field="started_at"):
    claims = {"iss": issuer, "scope": scope, "as_of": stamp(as_of), order_field: stamp(order_date), "id": record_id}
    return jwt.encode(claims, signing_key, algorithm="HS256")


def report_scope_key(actor, workspace_id, room_id, user_id, days, source):
    # An admin's selected account identifies the history even when its managed workspace changes.
    scope = [actor.role, actor.user_id, None if user_id else workspace_id, room_id, user_id, days]
    if source is not None:
        scope.append(source)
    return scope


def decode_exception_snapshot(snapshot, scope, signing_key):
    try:
        claims = jwt.decode(snapshot, signing_key, algorithms=["HS256"], issuer=EXCEPTION_SNAPSHOT_ISSUER,
                            options={"require": ["iss", "scope", "as_of"]})
        if claims["scope"] == scope:
            return datetime.fromisoformat(claims["as_of"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        pass
    raise ApiError(422, "invalid_snapshot", "异常快照不适用于当前筛选。")


def dashboard_scene_scope(start, end, as_of, workspace_id, room_id, source, *, user_id=None):
    query = select(LiveSession.id, LiveSession.workspace_id, LiveSession.user_id, LiveSession.started_at).where(
        LiveSession.mode == "attended", LiveSession.started_at >= start,
        LiveSession.started_at < end, LiveSession.started_at <= as_of,
    )
    return filter_scenes(query, workspace_id, room_id, source, user_id=user_id)


def dashboard_scene_facts(db, scope, as_of):
    replies = select(PlaybackTask.session_id, func.count().label("total")).select_from(PlaybackTask).join(
        scope, scope.c.id == PlaybackTask.session_id,
    ).join(LiveSession, LiveSession.id == PlaybackTask.session_id).where(
        PlaybackTask.kind == "reply", has_device_completion(as_of),
    ).group_by(PlaybackTask.session_id).subquery()
    faults = select(LiveIncident.session_id, LiveIncident.code, func.count().label("total")).join(
        scope, scope.c.id == LiveIncident.session_id,
    ).where(LiveIncident.code != DEVICE_TRANSFER_EVENT, LiveIncident.occurred_at <= as_of).group_by(
        LiveIncident.session_id, LiveIncident.code,
    ).subquery()
    query = select(scope.c.id, scope.c.user_id, scope.c.started_at, func.coalesce(replies.c.total, 0),
                   faults.c.code, faults.c.total).select_from(scope).outerjoin(
        replies, replies.c.session_id == scope.c.id,
    ).outerjoin(faults, faults.c.session_id == scope.c.id).order_by(scope.c.id)
    with db.execute(query.execution_options(yield_per=512)) as rows:
        for _, scene_rows in groupby(rows, key=lambda row: row.id):
            scene_id, user_id, started_at, reply_count, code, count = next(scene_rows)
            incidents = {row.code: row.total for row in scene_rows}
            if code is not None:
                incidents[code] = count
            yield scene_id, user_id, utc(started_at), reply_count, incidents


def dashboard_result(db, request, actor, days, workspace_id, *, room_id=None, user_id=None, source=None, overview=False,
                     cursor=None, limit):
    scope_key = report_scope_key(actor, workspace_id, room_id, user_id, days, source)
    cursor_scope = [*scope_key, overview]
    signing_key = request.app.state.settings.signing_key
    as_of, cursor_start, cursor_id = (decode_report_cursor(cursor, cursor_scope, signing_key) if cursor is not None
                                     else (datetime.now(UTC), None, None))
    start, end = validated_report_window(as_of, days)
    times = {"as_of": stamp(as_of), "window_start": stamp(start), "window_end": stamp(end)}
    scope = dashboard_scene_scope(start, end, as_of, workspace_id, room_id, source, user_id=user_id)
    cohort = scope.cte("dashboard_scenes")
    page = select(LiveSession, Workspace.name).join(cohort, cohort.c.id == LiveSession.id).join(
        Workspace, Workspace.id == LiveSession.workspace_id,
    )
    if cursor is not None:
        page = page.where(or_(LiveSession.started_at < cursor_start,
                              and_(LiveSession.started_at == cursor_start, LiveSession.id < cursor_id)))
    page_rows = db.execute(page.order_by(LiveSession.started_at.desc(), LiveSession.id.desc()).limit(limit + 1)).all()
    next_cursor = None
    if len(page_rows) > limit:
        last_scene = page_rows[limit - 1][0]
        next_cursor = encode_report_cursor(cursor_scope, signing_key, as_of, last_scene.started_at, last_scene.id)
    page = page_rows[:limit]
    merchants = scene_merchant_fields(db, [row for row, _ in page]) if actor.role == "platform_admin" else {}
    page_items = {
        row.id: {**session_view(row), "workspace_name": name, **merchants.get(row.id, {}),
                 "reply_count": 0, "incident_count": 0}
        for row, name in page
    }
    if cursor is not None:
        cohort = scope.where(LiveSession.id.in_(page_items)).cte("dashboard_page")

    day_counts = trend_days(start, days)
    accounts = set()
    counts = Counter()
    exception_counts = Counter()
    for scene_id, owner_id, started_at, replies, incidents in dashboard_scene_facts(db, cohort, as_of):
        incident_count = sum(incidents.values())
        if scene_id in page_items:
            page_items[scene_id].update(reply_count=replies, incident_count=incident_count)
        if cursor is None:
            if owner_id is not None:
                accounts.add(owner_id)
            counts.update(session_count=1, reply_count=replies, incident_count=incident_count,
                          incident_session_count=int(bool(incidents)))
            if not overview:
                day = day_counts[started_at.astimezone(SHANGHAI).date().isoformat()]
                day["session_count"] += 1
                day["reply_count"] += replies
                day["incident_session_count"] += int(bool(incidents))
                exception_counts.update(incidents)

    result = {**times, "sessions": {"items": list(page_items.values()), "next_cursor": next_cursor}}
    if cursor is not None:
        return result

    summary = {**times, "active_users": len(accounts),
               "active_sessions": running_sessions(db, as_of, workspace_id, room_id, source, user_id=user_id),
               "online_devices": device_status(db, as_of, workspace_id)["online_devices"],
               **{key: counts[key] for key in ("session_count", "reply_count", "incident_count", "incident_session_count")}}
    result["summary"] = summary
    if not overview:
        exceptions = {"items": [{"code": code, "count": count} for code, count in sorted(exception_counts.items())]}
        if exception_counts:
            claims = {"iss": EXCEPTION_SNAPSHOT_ISSUER, "scope": scope_key, "as_of": times["as_of"]}
            exceptions["snapshot"] = jwt.encode(claims, signing_key, algorithm="HS256")
        result.update(
            trends={"items": list(day_counts.values())},
            exceptions=exceptions,
            playback_latency={**times, **playback_latency_report(db, as_of, start, end, workspace_id, room_id,
                                                               source=source, scene_owner=report_scene_owner(workspace_id, user_id))},
            comment_outcomes=comment_outcomes(db, cohort, as_of, source=source),
        )
    return result


def validate_report_room(db, room_id, workspace_id):
    if room_id:
        room = db.get(Room, room_id)
        if not room or room.workspace_id != workspace_id:
            raise ApiError(404, "room_not_found", "房间不存在。")


@reports_router.get("/reports/dashboard")
def merchant_dashboard(request: Request, db: Snapshot, range_days: int = 7, room_id: str | None = None,
                       source: ReportSource | None = None,
                       cursor: str | None = Query(None, min_length=1, max_length=1200),
                       limit: int = Query(50, ge=1, le=100)):
    actor = require_merchant(get_principal(request, db))
    validate_report_room(db, room_id, actor.workspace_id)
    result = dashboard_result(db, request, actor, range_days, actor.workspace_id, room_id=room_id,
                              source=source, cursor=cursor, limit=limit)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/admin/analytics/dashboard")
def admin_dashboard(request: Request, db: Snapshot, range_days: int = 7, user_id: str | None = None,
                    source: ReportSource | None = None,
                    overview: bool = False, cursor: str | None = Query(None, min_length=1, max_length=1200),
                    limit: int = Query(50, ge=1, le=100)):
    actor = require_admin(get_principal(request, db))
    workspace_id = merchant_account(db, user_id)[1].id if user_id else None
    result = dashboard_result(db, request, actor, range_days, workspace_id, user_id=user_id, source=source,
                              overview=overview, cursor=cursor, limit=limit)
    if "summary" in result:
        result["summary"]["account_status"] = account_status_counts(db, datetime.fromisoformat(result["as_of"]), user_id)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


def diagnostic_session_result(db, request, actor, days, workspace_id, *, room_id=None, user_id=None, source=None,
                              cursor=None, limit):
    scope = report_scope_key(actor, workspace_id, room_id, user_id, days, source)
    signing_key = request.app.state.settings.signing_key
    cursor_format = {"issuer": DIAGNOSTIC_CURSOR_ISSUER, "order_field": "created_at"}
    as_of = datetime.now(UTC)
    if cursor is not None:
        as_of, before, before_id = decode_report_cursor(cursor, scope, signing_key, **cursor_format)
    start, end = validated_report_window(as_of, days)
    query = select(LiveSession, Workspace.name).select_from(LiveSession).join(
        Workspace, Workspace.id == LiveSession.workspace_id,
    ).where(
        LiveSession.status != "ready", LiveSession.created_at >= start,
        LiveSession.created_at < end, LiveSession.created_at <= as_of,
        or_(LiveSession.mode == "shadow", and_(LiveSession.mode == "attended", LiveSession.started_at.is_(None))),
    )
    query = filter_scenes(query, workspace_id, room_id, source, user_id=user_id)
    if cursor is not None:
        query = query.where(or_(LiveSession.created_at < before,
                                and_(LiveSession.created_at == before, LiveSession.id < before_id)))
    rows = db.execute(query.order_by(LiveSession.created_at.desc(), LiveSession.id.desc()).limit(limit + 1)).all()
    page = rows[:limit]
    comment_counts = {}
    if page:
        comment_counts = {scene_id: (total, seen_at) for scene_id, total, seen_at in db.execute(
            select(CommentEvent.session_id, func.count(), func.max(CommentEvent.received_at)).join(
                LiveSession, LiveSession.id == CommentEvent.session_id,
            ).where(
                CommentEvent.session_id.in_([row.id for row, _ in page]),
                CommentEvent.source.in_(("douyinlive", "fixture")), CommentEvent.source == LiveSession.source,
                CommentEvent.received_at <= as_of,
            ).group_by(CommentEvent.session_id),
        )}
    merchants = scene_merchant_fields(db, [row for row, _ in page]) if actor.role == "platform_admin" else {}
    items = []
    for row, workspace_name in page:
        count, last_at = comment_counts.get(row.id, (0, None))
        items.append({
            "id": row.id, "workspace_name": workspace_name, "room_label": row.room_label,
            **merchants.get(row.id, {}),
            "mode": row.mode, "source": row.source, "status": row.status,
            "status_reason_code": safe_status_reason_code(row.status_reason_code), "created_at": stamp(row.created_at),
            "started_at": stamp(row.started_at), "ended_at": stamp(row.ended_at),
            "comment_count": count, "last_comment_at": stamp(last_at),
        })
    next_cursor = None
    if len(rows) > limit:
        last_scene = page[-1][0]
        next_cursor = encode_report_cursor(scope, signing_key, as_of, last_scene.created_at, last_scene.id, **cursor_format)
    return {"as_of": stamp(as_of), "window_start": stamp(start), "window_end": stamp(end),
            "items": items, "next_cursor": next_cursor}


@reports_router.get("/reports/diagnostic-sessions")
def merchant_diagnostic_sessions(request: Request, db: Snapshot, range_days: int = 7, room_id: str | None = None,
                                 source: ReportSource | None = None,
                                 cursor: str | None = Query(None, min_length=1, max_length=1200),
                                 limit: int = Query(50, ge=1, le=100)):
    actor = require_merchant(get_principal(request, db))
    validate_report_room(db, room_id, actor.workspace_id)
    result = diagnostic_session_result(db, request, actor, range_days, actor.workspace_id, room_id=room_id,
                                       source=source, cursor=cursor, limit=limit)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/admin/analytics/diagnostic-sessions")
def admin_diagnostic_sessions(request: Request, db: Snapshot, range_days: int = 7, user_id: str | None = None,
                              source: ReportSource | None = None,
                              cursor: str | None = Query(None, min_length=1, max_length=1200),
                              limit: int = Query(50, ge=1, le=100)):
    actor = require_admin(get_principal(request, db))
    workspace_id = merchant_account(db, user_id)[1].id if user_id else None
    result = diagnostic_session_result(db, request, actor, range_days, workspace_id, user_id=user_id,
                                       source=source, cursor=cursor, limit=limit)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


def exception_event_result(db, request, actor, days, workspace_id, code, snapshot, *, room_id=None, user_id=None,
                           source=None, cursor=None, limit):
    scope = report_scope_key(actor, workspace_id, room_id, user_id, days, source)
    signing_key = request.app.state.settings.signing_key
    as_of = decode_exception_snapshot(snapshot, scope, signing_key)
    start, end = validated_report_window(as_of, days)
    scenes = dashboard_scene_scope(start, end, as_of, workspace_id, room_id, source, user_id=user_id).add_columns(
        LiveSession.room_label, LiveSession.source,
    ).subquery()
    query = select(LiveIncident.id, LiveIncident.session_id, LiveIncident.code, LiveIncident.occurred_at,
                   scenes.c.room_label, Workspace.name.label("workspace_name"), scenes.c.source,
                   scenes.c.user_id, scenes.c.workspace_id).select_from(LiveIncident).join(
        scenes, scenes.c.id == LiveIncident.session_id,
    ).join(Workspace, Workspace.id == scenes.c.workspace_id).where(
        LiveIncident.code == code, LiveIncident.code != DEVICE_TRANSFER_EVENT, LiveIncident.occurred_at <= as_of,
    )
    cursor_scope = [*scope, code]
    cursor_format = {"issuer": EXCEPTION_CURSOR_ISSUER, "order_field": "occurred_at"}
    if cursor is not None:
        cursor_as_of, before, before_id = decode_report_cursor(cursor, cursor_scope, signing_key, **cursor_format)
        if cursor_as_of != as_of:
            raise ApiError(422, "invalid_cursor", "游标不适用于当前异常快照。")
        query = query.where(or_(LiveIncident.occurred_at < before,
                                and_(LiveIncident.occurred_at == before, LiveIncident.id < before_id)))
    rows = db.execute(query.order_by(LiveIncident.occurred_at.desc(), LiveIncident.id.desc()).limit(limit + 1)).all()
    page = rows[:limit]
    merchants = scene_merchant_fields(db, page) if actor.role == "platform_admin" else {}
    items = [{"id": row.id, "session_id": row.session_id, "code": row.code, "occurred_at": stamp(row.occurred_at),
              "room_label": row.room_label, "workspace_name": row.workspace_name, "source": row.source,
              **merchants.get(row.id, {})} for row in page]
    next_cursor = None
    if len(rows) > limit:
        last_event = rows[limit - 1]
        next_cursor = encode_report_cursor(cursor_scope, signing_key, as_of, last_event.occurred_at, last_event.id,
                                           **cursor_format)
    return {"as_of": stamp(as_of), "window_start": stamp(start), "window_end": stamp(end), "code": code,
            "items": items, "next_cursor": next_cursor}


@reports_router.get("/reports/exception-events")
def merchant_exception_events(request: Request, db: Snapshot, code: str = Query(min_length=1, max_length=64),
                              snapshot: str = Query(min_length=1, max_length=1200), range_days: int = 7,
                              room_id: str | None = None, source: ReportSource | None = None,
                              cursor: str | None = Query(None, min_length=1, max_length=1200),
                              limit: int = Query(20, ge=1, le=100)):
    actor = require_merchant(get_principal(request, db))
    validate_report_room(db, room_id, actor.workspace_id)
    result = exception_event_result(db, request, actor, range_days, actor.workspace_id, code, snapshot,
                                    room_id=room_id, source=source, cursor=cursor, limit=limit)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/admin/analytics/exception-events")
def admin_exception_events(request: Request, db: Snapshot, code: str = Query(min_length=1, max_length=64),
                           snapshot: str = Query(min_length=1, max_length=1200), range_days: int = 7,
                           user_id: str | None = None, source: ReportSource | None = None,
                           cursor: str | None = Query(None, min_length=1, max_length=1200),
                           limit: int = Query(20, ge=1, le=100)):
    actor = require_admin(get_principal(request, db))
    workspace_id = merchant_account(db, user_id)[1].id if user_id else None
    result = exception_event_result(db, request, actor, range_days, workspace_id, code, snapshot,
                                    user_id=user_id, source=source, cursor=cursor, limit=limit)
    return success(request, result, headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/reports/device-status")
def merchant_device_status(request: Request, db: Db, actor: Merchant):
    return success(request, device_status(db, datetime.now(UTC), actor.workspace_id), headers=REDACT_HEADERS)


@reports_router.get("/reports/{report}")
def merchant_report(report: Report, request: Request, db: Db, actor: Merchant, range_days: int = 7,
                    room_id: str | None = None, source: ReportSource | None = None,
                    cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    validate_report_room(db, room_id, actor.workspace_id)
    result = report_result(db, report, range_days, actor.workspace_id, room_id, cursor, limit, source=source)
    headers = {"Cache-Control": "private, no-store"} if report == "playback-latency" else None
    return success(request, result, headers=headers)


@reports_router.get("/admin/analytics/{report}")
def admin_report(report: Report, request: Request, db: Db, actor: Admin, range_days: int = 7,
                 user_id: str | None = None, source: ReportSource | None = None,
                 cursor: str | None = None, limit: int = Query(50, ge=1, le=100)):
    workspace_id = None
    if user_id:
        _, workspace, _ = merchant_account(db, user_id)
        workspace_id = workspace.id
    now = datetime.now(UTC)
    result = report_result(db, report, range_days, workspace_id, None, cursor, limit,
                           now=now, source=source, admin=True, user_id=user_id)
    if report == "summary":
        result["account_status"] = account_status_counts(db, now, user_id)
    headers = PRIVATE_REPORT_HEADERS if report in {"playback-latency", "sessions"} else None
    return success(request, result, headers=headers)


def report_detail(db, session_id, workspace_id):
    now = datetime.now(UTC)
    row = db.get(LiveSession, session_id)
    if not row or workspace_id is not None and row.workspace_id != workspace_id:
        raise ApiError(404, "session_not_found", "场次不存在。")
    completions, incidents = report_counts(db, [row.id], now, kinds=("reply", "narration"))
    workspace = db.get(Workspace, row.workspace_id)
    device_transfers = db.scalars(select(LiveIncident.occurred_at).where(
        LiveIncident.session_id == row.id, LiveIncident.code == DEVICE_TRANSFER_EVENT,
    ).order_by(LiveIncident.occurred_at, LiveIncident.id))
    detail = {**session_view(row), "workspace_name": workspace.name, "created_at": stamp(row.created_at),
              "reply_count": completions.get((row.id, "reply"), 0),
              "narration_count": completions.get((row.id, "narration"), 0),
              "pipeline": pipeline_snapshot(db, row, now=now),
              "device_transfers": [{"occurred_at": stamp(occurred_at)} for occurred_at in device_transfers],
              "incident_count": len(incidents), "incidents": [{"code": item.code, "occurred_at": stamp(item.occurred_at)} for item in incidents]}
    if workspace_id is not None:
        detail["comment_decisions"] = recent_comments(db, row.id, 20)
    else:
        detail.update(scene_merchant_fields(db, (row,))[row.id])
    return detail


@reports_router.get("/reports/sessions/{session_id}")
def merchant_detail(session_id: str, request: Request, db: Snapshot):
    actor = require_merchant(get_principal(request, db))
    return success(request, report_detail(db, session_id, actor.workspace_id), headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/reports/sessions/{session_id}/comment-review")
def merchant_comment_review(session_id: str, request: Request, db: Snapshot,
                            cursor: str | None = Query(None, min_length=1, max_length=1200),
                            limit: int = Query(20, ge=1, le=50)):
    actor = require_merchant(get_principal(request, db))
    scene = db.execute(select(LiveSession.room_id, LiveSession.source).where(
        LiveSession.id == session_id, LiveSession.workspace_id == actor.workspace_id,
    )).one_or_none()
    if scene is None:
        raise ApiError(404, "session_not_found", "场次不存在。")
    scope = [actor.user_id, actor.workspace_id, session_id, scene.source]
    signing_key = request.app.state.settings.signing_key
    cursor_format = {"issuer": COMMENT_REVIEW_CURSOR_ISSUER, "order_field": "received_at"}
    as_of = datetime.now(UTC)
    query = select(CommentEvent.id, CommentEvent.text, CommentEvent.received_at, CommentEvent.reason_code).where(
        CommentEvent.session_id == session_id, CommentEvent.source == scene.source,
        CommentEvent.reply_action == "handoff", CommentEvent.reason_code.in_(("no_match", "model_abstained")),
    )
    if cursor is not None:
        as_of, before, before_id = decode_report_cursor(cursor, scope, signing_key, **cursor_format)
        query = query.where(or_(CommentEvent.received_at < before,
                                and_(CommentEvent.received_at == before, CommentEvent.id < before_id)))
    rows = db.execute(query.where(CommentEvent.received_at <= as_of)
                      .order_by(CommentEvent.received_at.desc(), CommentEvent.id.desc()).limit(limit + 1)).all()
    items = [{"id": row.id, "text": row.text or None, "received_at": stamp(row.received_at),
              "reason_code": row.reason_code} for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = encode_report_cursor(scope, signing_key, as_of, last.received_at, last.id, **cursor_format)
    return success(request, {"session_id": session_id, "room_id": scene.room_id, "items": items, "next_cursor": next_cursor},
                   headers=PRIVATE_REPORT_HEADERS)


@reports_router.get("/admin/analytics/sessions/{session_id}")
def admin_detail(session_id: str, request: Request, db: Snapshot):
    require_admin(get_principal(request, db))
    return success(request, report_detail(db, session_id, None), headers=PRIVATE_REPORT_HEADERS)
