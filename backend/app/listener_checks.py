import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, Field, field_validator, model_validator
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from .accounts import Input
from .contracts import ApiError, success
from .db import as_utc, get_db, get_read_snapshot, iso, new_id, utc_now
from .listener_check_models import ListenerCheck
from .mutations import idempotent
from .playback_latency import MILLISECOND, valid_playing_receipt
from .runtime_contracts import RECEIPT_STATUSES, TERMINAL_RECEIPT_STATUSES, safe_receipt_error_code
from .runtime_models import CommentEvent, LiveSession, PlaybackReceipt, PlaybackTask
from .security import Principal, get_principal, require_admin, require_merchant


router = APIRouter()
ReadDb = Annotated[Session, Depends(get_read_snapshot)]
WriteDb = Annotated[Session, Depends(get_db)]
Merchant = Annotated[Principal, Depends(require_merchant)]
PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}
OBSERVATION_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                                   r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})", re.IGNORECASE)


class ListenerCheckInput(Input):
    task_id: str = Field(min_length=1, max_length=36)
    result: Literal["audible", "partial", "not_audible"]
    observed_at: AwareDatetime | None = None
    delay_ms: int | None = Field(None, ge=0, le=2**31 - 1, strict=True)
    device_label: str | None = Field(None, max_length=64)
    note: str | None = Field(None, max_length=240)

    @field_validator("observed_at", mode="before")
    @classmethod
    def check_timestamp_format(cls, value):
        if value is not None and (not isinstance(value, str) or not OBSERVATION_TIMESTAMP.fullmatch(value)):
            raise ValueError("请提供带时区的 RFC3339 时间")
        return value

    @field_validator("observed_at")
    @classmethod
    def normalize_timestamp(cls, value):
        try:
            return as_utc(value) if value is not None else None
        except OverflowError as exc:
            raise ValueError("观众观察时间超出范围") from exc

    @model_validator(mode="after")
    def validate_result_delay(self):
        if self.result == "not_audible" and self.delay_ms is not None:
            raise ValueError("未听到音频时不能登记起播延迟")
        return self


def scoped_scene(db, session_id, workspace_id):
    query = select(LiveSession).where(LiveSession.id == session_id)
    if workspace_id is not None:
        query = query.where(LiveSession.workspace_id == workspace_id)
    scene = db.scalar(query) if "\0" not in session_id else None
    if scene is None:
        raise ApiError(404, "session_not_found", "场次不存在。")
    return scene


def receipt_window(scene, as_of):
    return and_(
        PlaybackReceipt.device_id == func.coalesce(PlaybackTask.delivery_device_id, scene.device_id),
        PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
        PlaybackReceipt.received_at <= as_of,
    )


def first_receipt_time(scene, as_of, statuses, *conditions):
    return select(func.min(PlaybackReceipt.received_at)).where(
        PlaybackReceipt.task_id == PlaybackTask.id, PlaybackReceipt.status.in_(statuses),
        receipt_window(scene, as_of), *conditions,
    ).correlate(PlaybackTask, CommentEvent).scalar_subquery()


def dispatched_tasks(db, scene, as_of, task_id, limit):
    if scene.mode != "attended" or (task_id is not None and "\0" in task_id):
        return []
    effective_at = func.coalesce(PlaybackTask.dispatched_at, first_receipt_time(scene, as_of, RECEIPT_STATUSES))
    completed_at = first_receipt_time(scene, as_of, ("completed",)).label("device_completed_at")
    query = select(PlaybackTask.id, PlaybackTask.kind, PlaybackTask.status, PlaybackTask.dispatched_at, completed_at).where(
        PlaybackTask.session_id == scene.id, PlaybackTask.kind.in_(("reply", "narration")),
        effective_at >= PlaybackTask.created_at, effective_at <= as_of,
    )
    if task_id is not None:
        query = query.where(PlaybackTask.id == task_id)
    return db.execute(query.order_by(effective_at.desc(), PlaybackTask.id.desc()).limit(limit)).all()


def terminal_receipts(db, scene, task_ids, as_of):
    if not task_ids:
        return {}
    ranked = select(
        PlaybackReceipt.task_id, PlaybackReceipt.status, PlaybackReceipt.received_at, PlaybackReceipt.error_code,
        func.row_number().over(
            partition_by=PlaybackReceipt.task_id,
            order_by=(PlaybackReceipt.received_at, PlaybackReceipt.ack_seq, PlaybackReceipt.event_id),
        ).label("position"),
    ).join(PlaybackTask, PlaybackTask.id == PlaybackReceipt.task_id).where(
        PlaybackTask.session_id == scene.id, PlaybackReceipt.task_id.in_(task_ids),
        PlaybackReceipt.status.in_(TERMINAL_RECEIPT_STATUSES), receipt_window(scene, as_of),
    ).subquery()
    return {row.task_id: {"status": row.status, "received_at": iso(row.received_at),
                          "error_code": safe_receipt_error_code(row.status, row.error_code)}
            for row in db.execute(select(ranked).where(ranked.c.position == 1))}


def latest_checks(db, task_ids, as_of, *, include_private):
    if not task_ids:
        return {}
    columns = [ListenerCheck.id, ListenerCheck.task_id, ListenerCheck.result,
               ListenerCheck.observed_at, ListenerCheck.recorded_at, ListenerCheck.delay_ms]
    if include_private:
        columns.extend((ListenerCheck.device_label, ListenerCheck.note))
    ranked = select(
        *columns,
        func.count().over(partition_by=ListenerCheck.task_id).label("check_count"),
        func.row_number().over(
            partition_by=ListenerCheck.task_id,
            order_by=(ListenerCheck.observed_at.desc(), ListenerCheck.recorded_at.desc(), ListenerCheck.id.desc()),
        ).label("position"),
    ).where(ListenerCheck.task_id.in_(task_ids), ListenerCheck.recorded_at <= as_of).subquery()
    return {row.task_id: row for row in db.execute(select(ranked).where(ranked.c.position == 1))}


def check_view(check, *, include_private=False, include_id=True):
    result = {"result": check.result, "delay_ms": check.delay_ms,
              "observed_at": iso(check.observed_at), "recorded_at": iso(check.recorded_at)}
    if include_id:
        result["id"] = check.id
    if include_private:
        result.update(device_label=check.device_label, note=check.note)
    return result


def listener_report(db, scene, task_id, limit, *, include_private):
    now = utc_now()
    tasks = dispatched_tasks(db, scene, now, task_id, limit)
    if task_id is not None and not tasks:
        raise ApiError(404, "listener_task_not_found", "场次没有这个已派发任务。")
    task_ids = [task.id for task in tasks]
    checks = latest_checks(db, task_ids, now, include_private=include_private)
    receipts = terminal_receipts(db, scene, task_ids, now)
    items = []
    for task in tasks:
        latest = checks.get(task.id)
        items.append({
            "task_id": task.id, "kind": task.kind, "status": task.status,
            "dispatched_at": iso(task.dispatched_at), "device_completed_at": iso(task.device_completed_at),
            "device_terminal_receipt": receipts.get(task.id),
            "check_count": latest.check_count if latest is not None else 0,
            "latest_check": check_view(latest, include_private=include_private) if latest is not None else None,
        })
    return {"session_id": scene.id, "source": scene.source, "as_of": iso(now), "items": items}


def observed_time(value, as_of):
    return iso(value) if value is not None and as_utc(value) <= as_of else None


def task_evidence(db, scene, task_id):
    now = utc_now()
    tasks = dispatched_tasks(db, scene, now, task_id, 1)
    if not tasks:
        raise ApiError(404, "listener_task_not_found", "场次没有这个已派发任务。")
    task = tasks[0]
    accepted = first_receipt_time(scene, now, ("accepted",)).label("accepted_at")
    playing = first_receipt_time(scene, now, ("playing",), valid_playing_receipt(
        func.coalesce(CommentEvent.received_at, PlaybackTask.created_at),
    )).label("playing_at")
    facts = db.execute(select(
        PlaybackTask.generation, PlaybackTask.created_at, PlaybackTask.generation_started_at,
        PlaybackTask.audio_ready_at, PlaybackTask.expires_at, PlaybackTask.duration_ms,
        CommentEvent.id.label("event_id"), CommentEvent.source_at, CommentEvent.received_at,
        CommentEvent.decision, CommentEvent.reason_code, accepted, playing,
    ).select_from(PlaybackTask).outerjoin(CommentEvent, and_(
        CommentEvent.id == PlaybackTask.comment_id, CommentEvent.session_id == scene.id,
        PlaybackTask.kind == "reply", CommentEvent.source == scene.source, CommentEvent.received_at <= now,
    )).where(PlaybackTask.id == task.id, PlaybackTask.session_id == scene.id)).one()

    trigger = None
    latency = None
    if facts.event_id is not None:
        trigger = {"event_id": facts.event_id, "source_at": observed_time(facts.source_at, now),
                   "received_at": iso(facts.received_at), "decision": facts.decision, "reason_code": facts.reason_code}
        if facts.playing_at is not None:
            latency = (as_utc(facts.playing_at) - as_utc(facts.received_at)) // MILLISECOND

    latest = latest_checks(db, [task.id], now, include_private=False).get(task.id)
    terminal = terminal_receipts(db, scene, [task.id], now).get(task.id)
    return {
        "schema_version": 1, "as_of": iso(now),
        "scene": {"id": scene.id, "source": scene.source, "mode": scene.mode, "status": scene.status,
                  "started_at": observed_time(scene.started_at, now), "ended_at": observed_time(scene.ended_at, now)},
        "task": {"id": task.id, "kind": task.kind, "status": task.status, "generation": facts.generation,
                 "queued_at": iso(facts.created_at), "generation_started_at": observed_time(facts.generation_started_at, now),
                 "audio_ready_at": observed_time(facts.audio_ready_at, now), "dispatched_at": iso(task.dispatched_at),
                 "expires_at": iso(facts.expires_at), "duration_ms": facts.duration_ms},
        "trigger": trigger,
        "device": {"accepted_at": iso(facts.accepted_at), "playing_at": iso(facts.playing_at),
                   "completed_at": iso(task.device_completed_at), "receive_to_play_ms": latency,
                   "terminal_receipt": terminal},
        "listener": {"check_count": latest.check_count if latest is not None else 0,
                     "latest_check": check_view(latest, include_id=False) if latest is not None else None},
    }


@router.get("/reports/sessions/{session_id}/tasks/{task_id}/evidence")
def merchant_task_evidence(session_id: str, task_id: str, request: Request, db: ReadDb):
    actor = require_merchant(get_principal(request, db))
    scene = scoped_scene(db, session_id, actor.workspace_id)
    return success(request, task_evidence(db, scene, task_id), headers=PRIVATE_HEADERS)


@router.get("/admin/analytics/sessions/{session_id}/tasks/{task_id}/evidence")
def admin_task_evidence(session_id: str, task_id: str, request: Request, db: ReadDb):
    require_admin(get_principal(request, db))
    scene = scoped_scene(db, session_id, None)
    return success(request, task_evidence(db, scene, task_id), headers=PRIVATE_HEADERS)


@router.get("/reports/sessions/{session_id}/listener-checks")
def merchant_listener_checks(session_id: str, request: Request, db: ReadDb,
                             task_id: str | None = Query(None, min_length=1, max_length=36),
                             limit: int = Query(20, ge=1, le=100)):
    actor = require_merchant(get_principal(request, db))
    scene = scoped_scene(db, session_id, actor.workspace_id)
    return success(request, listener_report(db, scene, task_id, limit, include_private=True), headers=PRIVATE_HEADERS)


@router.get("/admin/analytics/sessions/{session_id}/listener-checks")
def admin_listener_checks(session_id: str, request: Request, db: ReadDb,
                          task_id: str | None = Query(None, min_length=1, max_length=36),
                          limit: int = Query(20, ge=1, le=100)):
    require_admin(get_principal(request, db))
    scene = scoped_scene(db, session_id, None)
    return success(request, listener_report(db, scene, task_id, limit, include_private=False), headers=PRIVATE_HEADERS)


@router.post("/reports/sessions/{session_id}/listener-checks")
def record_listener_check(session_id: str, payload: ListenerCheckInput, request: Request, db: WriteDb, actor: Merchant):
    scene = scoped_scene(db, session_id, actor.workspace_id)
    if "\0" in payload.task_id:
        raise ApiError(404, "listener_task_not_found", "场次没有这个任务。")

    def mutate():
        now = utc_now()
        if not dispatched_tasks(db, scene, now, payload.task_id, 1):
            own_task = db.scalar(select(PlaybackTask.id).where(
                PlaybackTask.id == payload.task_id, PlaybackTask.session_id == scene.id,
            ))
            if not own_task:
                raise ApiError(404, "listener_task_not_found", "场次没有这个任务。")
            raise ApiError(409, "task_not_dispatched", "只有已派发的任务可以登记观众观察。")
        observed = payload.observed_at or now
        if observed > now:
            raise ApiError(422, "invalid_observed_at", "观众观察时间不能晚于登记时间。")
        check = ListenerCheck(id=new_id(), task_id=payload.task_id, recorded_by=actor.user_id, result=payload.result,
                              observed_at=observed, recorded_at=now, delay_ms=payload.delay_ms,
                              device_label=payload.device_label or None, note=payload.note or None)
        db.add(check)
        return 201, {"task_id": check.task_id, **check_view(check)}, PRIVATE_HEADERS

    response = idempotent(request, db, actor, f"listener_check:{session_id}", payload.model_dump(mode="json"),
                          mutate, secret=True)
    response.headers.update(PRIVATE_HEADERS)
    return response
