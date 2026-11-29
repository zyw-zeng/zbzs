import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .accounts import Input
from .contracts import ApiError, success
from .db import as_utc, get_db, get_read_snapshot, iso, new_id, utc_now
from .listener_check_models import ListenerCheck
from .mutations import idempotent
from .runtime_contracts import RECEIPT_STATUSES
from .runtime_models import LiveSession, PlaybackReceipt, PlaybackTask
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
    scene = db.scalar(query)
    if scene is None:
        raise ApiError(404, "session_not_found", "场次不存在。")
    return scene


def first_receipt_time(scene, as_of, statuses):
    return select(func.min(PlaybackReceipt.received_at)).where(
        PlaybackReceipt.task_id == PlaybackTask.id, PlaybackReceipt.status.in_(statuses),
        PlaybackReceipt.device_id == func.coalesce(PlaybackTask.delivery_device_id, scene.device_id),
        PlaybackReceipt.received_at >= func.coalesce(PlaybackTask.dispatched_at, PlaybackTask.created_at),
        PlaybackReceipt.received_at <= as_of,
    ).correlate(PlaybackTask).scalar_subquery()


def dispatched_tasks(db, scene, as_of, task_id, limit):
    if scene.mode != "attended":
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


def check_view(check, *, include_private=False):
    result = {"id": check.id, "result": check.result, "delay_ms": check.delay_ms,
              "observed_at": iso(check.observed_at), "recorded_at": iso(check.recorded_at)}
    if include_private:
        result.update(device_label=check.device_label, note=check.note)
    return result


def listener_report(db, scene, task_id, limit, *, include_private):
    now = utc_now()
    tasks = dispatched_tasks(db, scene, now, task_id, limit)
    if task_id is not None and not tasks:
        raise ApiError(404, "listener_task_not_found", "场次没有这个已派发任务。")
    checks = latest_checks(db, [task.id for task in tasks], now, include_private=include_private)
    items = []
    for task in tasks:
        latest = checks.get(task.id)
        items.append({
            "task_id": task.id, "kind": task.kind, "status": task.status,
            "dispatched_at": iso(task.dispatched_at), "device_completed_at": iso(task.device_completed_at),
            "check_count": latest.check_count if latest is not None else 0,
            "latest_check": check_view(latest, include_private=include_private) if latest is not None else None,
        })
    return {"session_id": scene.id, "source": scene.source, "as_of": iso(now), "items": items}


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
