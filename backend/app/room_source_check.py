import asyncio
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from math import ceil
from threading import Lock
from time import monotonic
from types import SimpleNamespace

from fastapi import APIRouter, Request, Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from .adapters.douyinlive import DouyinLiveAdapter
from .contracts import ApiError, success
from .db import as_utc, iso, utc_now
from .models import Room, get_active_room_grant
from .preflight import inspect_source
from .security import get_principal, require_merchant


OBSERVATION_SECONDS = 10
SOURCE_IO_SECONDS = 3
SOURCE_CLOSE_SECONDS = 1
ROOM_COOLDOWN_SECONDS = 15
MAX_ACTIVE_CHECKS = 2
MAX_RECENT_ROOMS = 128
MAX_REQUEST_BYTES = 512

router = APIRouter()


class RoomSourceCheckLimiter:
    """Bound temporary subscriptions and retry history within one API process."""

    def __init__(self):
        self._lock = Lock()
        self._active: set[str] = set()
        self._recent: dict[str, float] = {}

    @contextmanager
    def reserve(self, room_key: str):
        with self._lock:
            now = monotonic()
            self._recent = {key: until for key, until in self._recent.items() if until > now}
            retry_after = self._recent.get(room_key, now) - now
            if room_key in self._active or len(self._active) >= MAX_ACTIVE_CHECKS:
                retry_after = max(1, retry_after)
            if len(self._recent) >= MAX_RECENT_ROOMS:
                retry_after = max(retry_after, min(self._recent.values()) - now)
            if retry_after > 0:
                raise ApiError(429, "room_source_check_limited", "评论源正在检查或刚完成检查，请稍后重试。",
                               {"retry_after_seconds": ceil(retry_after)})
            self._active.add(room_key)
            self._recent[room_key] = now + ROOM_COOLDOWN_SECONDS
        try:
            yield
        finally:
            with self._lock:
                self._active.discard(room_key)


@dataclass(frozen=True)
class AuthorizedSourceRoom:
    workspace_id: str
    room_key: str
    grant_id: str
    grant_revision: int
    valid_until: datetime


def authorized_source_room(request: Request, room_id: str) -> AuthorizedSourceRoom:
    with request.app.state.session_factory() as db:
        actor = require_merchant(get_principal(request, db))
        room = db.scalar(select(Room).where(
            Room.id == room_id, Room.workspace_id == actor.workspace_id, Room.platform == "douyin",
        ))
        if room is None:
            raise ApiError(404, "resource_not_found", "资源不存在")
        grant = get_active_room_grant(db, room.workspace_id, room.room_key, room.platform)
        if grant is None:
            raise ApiError(403, "room_authorization_required", "房间没有有效授权")
        valid_until = min(actor.authenticated_until, actor.valid_until or actor.authenticated_until)
        if grant.valid_until is not None:
            valid_until = min(valid_until, as_utc(grant.valid_until))
        return AuthorizedSourceRoom(room.workspace_id, room.room_key, grant.id, grant.revision, valid_until)


async def validate_empty_request(request: Request) -> None:
    body = bytearray()
    invalid = ApiError(422, "invalid_request", "评论源检查只接受空请求体或空 JSON 对象。")
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_REQUEST_BYTES:
            raise invalid
        body.extend(chunk)
    if body:
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise invalid from None
        if payload != {}:
            raise invalid


async def wait_for_disconnect(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


@router.post("/rooms/{room_id}/source-check")
async def check_room_source(room_id: str, request: Request):
    await validate_empty_request(request)
    authorization = await run_in_threadpool(authorized_source_room, request, room_id)
    state = request.app.state
    checks = {"source_probe": "not_configured", "source_observation": "not_checked"}
    observation = None
    if state.runtime_fixture:
        checks["source_probe"] = "fixture"
    elif source := state.runtime_source:
        with state.room_source_check_limiter.reserve(authorization.room_key):
            try:
                adapter = DouyinLiveAdapter(source.http_url, source.ws_url, source.api_key,
                                            timestamp_unit=source.timestamp_unit, timestamp_field=source.timestamp_field,
                                            timeout_seconds=SOURCE_IO_SECONDS, close_timeout_seconds=SOURCE_CLOSE_SECONDS)
            except ValueError:
                checks["source_probe"] = "unavailable"
            else:
                checks["source_probe"] = "not_checked"
                # The CLI's strict observation mode waits for a verifiably fresh comment.
                args = SimpleNamespace(room_key=authorization.room_key, observe_seconds=OBSERVATION_SECONDS, mode="attended")
                inspection = asyncio.create_task(inspect_source(
                    adapter, args, checks, probe_timeout=SOURCE_IO_SECONDS, authorized_until=authorization.valid_until,
                ))
                disconnect = asyncio.create_task(wait_for_disconnect(request))
                try:
                    completed, _ = await asyncio.wait((inspection, disconnect), return_when=asyncio.FIRST_COMPLETED)
                    if disconnect in completed:
                        disconnect.result()
                        return Response(status_code=204)
                    observation = inspection.result()
                finally:
                    inspection.cancel()
                    disconnect.cancel()
                    await asyncio.gather(inspection, disconnect, return_exceptions=True)
        current = await run_in_threadpool(authorized_source_room, request, room_id)
        if current != authorization:
            raise ApiError(403, "room_authorization_required", "房间授权已变更，请重新检查")

    return success(request, {"room_id": room_id, "as_of": iso(utc_now()), "observation_seconds": OBSERVATION_SECONDS,
                             **checks, "observation": observation}, headers={"Cache-Control": "private, no-store"})
