"""Scoped server-sent events for the web control plane.

The dashboard already has read endpoints for every panel.  The event stream only
announces which read models changed, so it never carries comment text, answers,
tokens, or provider credentials.
"""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import get_db, iso, utc_now
from .models import AuditEvent
from .runtime_models import (
    CommentEvent,
    DeviceSignal,
    LiveIncident,
    LiveSession,
    PlaybackReceipt,
    PlaybackTask,
    RuntimeWorker,
)
from .security import Principal, get_principal
from .contracts import ApiError


router = APIRouter(tags=["realtime"])


def require_dashboard(principal: Principal = Depends(get_principal)) -> Principal:
    """Allow only browser sessions that can view the web dashboards."""

    if principal.aud != "live_web":
        raise ApiError(401, "invalid_audience", "请使用管理网页会话")
    if principal.role not in {"platform_admin", "merchant"}:
        raise ApiError(403, "permission_denied", "需要管理端或商户权限")
    if principal.role == "merchant" and principal.workspace_id is None:
        raise ApiError(403, "permission_denied", "商户未绑定工作区")
    return principal


def _aggregate(
    db: Session,
    model: Any,
    timestamp_column: Any,
    *,
    workspace_id: str | None,
    session_join: bool = False,
) -> dict[str, Any]:
    query = select(func.count(), func.max(timestamp_column)).select_from(model)
    if session_join:
        query = query.join(LiveSession, LiveSession.id == model.session_id)
    if workspace_id is not None:
        scope = LiveSession.workspace_id == workspace_id if session_join else model.workspace_id == workspace_id
        query = query.where(scope)
    count, latest = db.execute(query).one()
    return {"count": int(count or 0), "latest": iso(latest)}


def _grouped_counts(
    db: Session,
    model: Any,
    column: Any,
    *,
    workspace_id: str | None,
    session_join: bool = False,
) -> dict[str, int]:
    query = select(column, func.count()).select_from(model)
    if session_join:
        query = query.join(LiveSession, LiveSession.id == model.session_id)
    if workspace_id is not None:
        scope = LiveSession.workspace_id == workspace_id if session_join else model.workspace_id == workspace_id
        query = query.where(scope)
    return {str(value or "unknown"): int(count) for value, count in db.execute(query.group_by(column)).all()}


def _receipt_aggregate(db: Session, workspace_id: str | None) -> dict[str, Any]:
    query = (select(func.count(), func.max(PlaybackReceipt.received_at)).select_from(PlaybackReceipt)
             .join(PlaybackTask, PlaybackTask.id == PlaybackReceipt.task_id)
             .join(LiveSession, LiveSession.id == PlaybackTask.session_id))
    if workspace_id is not None:
        query = query.where(LiveSession.workspace_id == workspace_id)
    count, latest = db.execute(query).one()
    return {"count": int(count or 0), "latest": iso(latest)}


def build_realtime_signature(db: Session, workspace_id: str | None = None) -> dict[str, Any]:
    """Build a permission-safe change signature for one dashboard scope.

    A platform administrator passes ``None`` and sees all workspaces.  A merchant
    passes its workspace id.  Counts and timestamps make the signature detect
    inserts as well as state changes without exposing row contents.
    """

    operations = {
        "sessions": _aggregate(db, LiveSession, LiveSession.created_at, workspace_id=workspace_id),
        "session_status": _grouped_counts(db, LiveSession, LiveSession.status, workspace_id=workspace_id),
        "devices": _aggregate(db, DeviceSignal, DeviceSignal.seen_at, workspace_id=workspace_id),
        "tasks": _aggregate(db, PlaybackTask, PlaybackTask.created_at, workspace_id=workspace_id, session_join=True),
        "task_status": _grouped_counts(db, PlaybackTask, PlaybackTask.status, workspace_id=workspace_id, session_join=True),
        "workers": _aggregate(db, RuntimeWorker, RuntimeWorker.seen_at, workspace_id=None),
    }
    analytics = {
        "comments": _aggregate(db, CommentEvent, CommentEvent.received_at, workspace_id=workspace_id, session_join=True),
        "comment_decision": _grouped_counts(
            db, CommentEvent, CommentEvent.decision, workspace_id=workspace_id, session_join=True
        ),
        "receipts": _receipt_aggregate(db, workspace_id),
        "incidents": _aggregate(db, LiveIncident, LiveIncident.occurred_at, workspace_id=workspace_id, session_join=True),
    }
    users = {"audit": _aggregate(db, AuditEvent, AuditEvent.created_at, workspace_id=workspace_id)}
    return {"operations": operations, "analytics": analytics, "users": users}


def changed_topics(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Return the top-level dashboard topics changed between two signatures."""

    return [topic for topic in ("operations", "analytics", "users") if previous.get(topic) != current.get(topic)]


def _revision(signature: dict[str, Any]) -> str:
    encoded = json.dumps(signature, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _sse(event: str, event_id: str, data: dict[str, Any]) -> str:
    return f"id: {event_id}\nevent: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _read_signature(factory, workspace_id: str | None) -> dict[str, Any]:
    with factory() as db:
        return build_realtime_signature(db, workspace_id)


async def _event_stream(request: Request, workspace_id: str | None) -> AsyncIterator[str]:
    factory = request.app.state.session_factory
    previous: dict[str, Any] | None = None
    event_number = 0
    last_heartbeat = asyncio.get_running_loop().time()
    while True:
        if await request.is_disconnected():
            return
        current = await run_in_threadpool(_read_signature, factory, workspace_id)
        revision = _revision(current)
        topics = ["operations", "analytics", "users"] if previous is None else changed_topics(previous, current)
        if previous is None or topics:
            event_number += 1
            yield _sse(
                "snapshot" if previous is None else "update",
                f"{revision}-{event_number}",
                {"revision": revision, "topics": topics, "as_of": iso(utc_now())},
            )
            previous = current
            last_heartbeat = asyncio.get_running_loop().time()
        elif asyncio.get_running_loop().time() - last_heartbeat >= 15:
            yield ": keep-alive\n\n"
            last_heartbeat = asyncio.get_running_loop().time()
        await asyncio.sleep(1)


@router.get("/events")
async def events(request: Request, principal: Principal = Depends(require_dashboard)):
    """Stream scoped dashboard invalidation events over SSE."""

    return StreamingResponse(
        _event_stream(request, principal.workspace_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
