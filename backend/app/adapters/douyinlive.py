"""Consume the documented downstream interface of an independently operated douyinLive service."""

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_bytes
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ..db import as_utc, utc_now


MAX_FRAME_BYTES = 64 * 1024
MAX_COMMENT_LENGTH = 1000
COMMENT_MAX_AGE = timedelta(seconds=8)
TIMESTAMP_PROXIMITY_SECONDS = 60
SUPPORTED_SERVICE_TAG = "v2.3.2"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_STATUS_CODES = {
    "ROOM_ONLINE": "online",
    "ROOM_OFFLINE": "offline",
    "ACCOUNT_OFFLINE_NO_ROOM": "account_no_room",
    "ROOM_ENDED": "ended",
    "ROOM_NOT_FOUND": "not_found",
    "ROOM_STATUS_UNKNOWN": "unknown",
}


class SourceUnavailable(RuntimeError):
    pass


class _ServiceProbeFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class ServiceProbe:
    status: str
    tag: str | None = None


@dataclass(frozen=True)
class RoomProbe:
    status: str
    platform_session_id: str | None
    online: bool


@dataclass(frozen=True)
class RoomStatus:
    code: str
    status: str
    room_id: str
    received_at: datetime


@dataclass(frozen=True)
class CommentCandidate:
    text: str
    source_message_id: str | None
    source_at: datetime | None
    received_at: datetime
    platform_session_id: str | None
    fresh_for_playback: bool
    timestamp_evidence: tuple[str, str] | None = None

    def is_fresh_at(self, now: datetime) -> bool:
        return bool(self.fresh_for_playback and self.source_message_id and self.source_at
                    and now - COMMENT_MAX_AGE <= as_utc(self.source_at) <= now)


def _fixed_base(value: str, schemes: tuple[str, ...]) -> str:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ValueError("Invalid douyinLive endpoint") from exc
    if (parts.scheme not in schemes or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Invalid douyinLive endpoint")
    return value.rstrip("/")


def _room_key(live_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", live_id):
        raise ValueError("Invalid douyinLive room identifier")
    return live_id


def _numeric_id(value: object) -> str | None:
    if type(value) is int:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        number = int(value)
        return str(number) if 0 < number < 2**64 else None
    return None


def _source_time(value: str, unit: str) -> datetime | None:
    try:
        if unit == "milliseconds":
            return _EPOCH + timedelta(milliseconds=int(value))
        return _EPOCH + timedelta(seconds=int(value))
    except OverflowError:
        return None


def _timestamp_evidence(value: object, received: datetime) -> str:
    if value is None:
        return "missing"
    number = _numeric_id(value)
    if number is None:
        return "invalid"
    tolerance = timedelta(seconds=TIMESTAMP_PROXIMITY_SECONDS)
    matches = []
    for unit in ("seconds", "milliseconds"):
        interpreted = _source_time(number, unit)
        if interpreted is not None and abs(interpreted - received) <= tolerance:
            matches.append(unit)
    if len(matches) > 1:
        return "ambiguous"
    return matches[0] if matches else "outside_window"


class DouyinLiveAdapter:
    def __init__(self, http_base_url: str, ws_base_url: str, api_key: str, *,
                 timestamp_unit: str | None = None, timestamp_field: str = "common.createTime",
                 http_transport: httpx.AsyncBaseTransport | None = None, timeout_seconds: float = 5.0,
                 close_timeout_seconds: float | None = None):
        self.http_base_url = _fixed_base(http_base_url, ("http", "https"))
        websocket_base = _fixed_base(ws_base_url, ("ws", "wss"))
        self.ws_base_url = websocket_base if websocket_base.endswith("/ws") else websocket_base + "/ws"
        if not api_key.strip() or "\r" in api_key or "\n" in api_key:
            raise ValueError("A downstream douyinLive API key is required")
        if timestamp_unit not in (None, "seconds", "milliseconds") or timestamp_field not in ("common.createTime", "eventTime"):
            raise ValueError("Unsupported douyinLive timestamp contract")
        if timeout_seconds <= 0 or (close_timeout_seconds is not None and close_timeout_seconds <= 0):
            raise ValueError("douyinLive timeout must be positive")
        self._headers = {"Authorization": f"Bearer {api_key.strip()}"}
        self._timestamp_unit = timestamp_unit
        self._timestamp_field = timestamp_field
        self._transport = http_transport
        self._timeout = timeout_seconds
        self._close_timeout = timeout_seconds if close_timeout_seconds is None else close_timeout_seconds

    async def _get(self, path: str, *, authenticated: bool = True) -> tuple[int, bytes | None]:
        raw = bytearray()
        async with (asyncio.timeout(self._timeout),
                    httpx.AsyncClient(transport=self._transport, trust_env=False, timeout=self._timeout,
                                      follow_redirects=False) as client,
                    client.stream("GET", f"{self.http_base_url}{path}",
                                  headers=self._headers if authenticated else None) as response):
            if response.status_code != 200 or not authenticated:
                return response.status_code, None
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > MAX_FRAME_BYTES:
                    return response.status_code, None
                raw.extend(chunk)
            return response.status_code, bytes(raw)

    async def _service_data(self, path: str) -> dict:
        status, raw = await self._get(path)
        if status in (401, 403):
            raise _ServiceProbeFailure("credentials_rejected")
        if status != 200 or raw is None:
            raise _ServiceProbeFailure("unexpected_response")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise _ServiceProbeFailure("unexpected_response") from None
        data = body.get("data") if isinstance(body, dict) and body.get("ok") is True else None
        if not isinstance(data, dict):
            raise _ServiceProbeFailure("unexpected_response")
        return data

    async def _probe_websocket_route(self) -> None:
        # The empty room path is rejected before the pinned service acquires a room.
        route = httpx.URL(self.ws_base_url + "/")
        url = route.copy_with(scheme="https" if route.scheme == "wss" else "http")
        upgrade = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
                   "Sec-WebSocket-Key": base64.b64encode(token_bytes(16)).decode("ascii")}
        async with httpx.AsyncClient(transport=self._transport, trust_env=False, timeout=self._timeout,
                                     follow_redirects=False) as client:
            async with client.stream("GET", url, headers=upgrade) as anonymous:
                status = anonymous.status_code
            if status == 400 or status == 101 or 200 <= status < 300:
                raise _ServiceProbeFailure("auth_not_enforced")
            if status != 401:
                raise _ServiceProbeFailure("websocket_route_unavailable")
            async with client.stream("GET", url, headers={**upgrade, **self._headers}) as authorized:
                if authorized.status_code in (401, 403):
                    raise _ServiceProbeFailure("websocket_credentials_rejected")
                if authorized.status_code != 400:
                    raise _ServiceProbeFailure("websocket_route_unavailable")

    async def probe_service(self) -> ServiceProbe:
        tag = None
        unreachable = "unreachable"
        try:
            async with asyncio.timeout(self._timeout):
                health = await self._service_data("/api/v1/health")
                if health.get("status") != "ok" or not isinstance(health.get("tag"), str):
                    raise _ServiceProbeFailure("unexpected_response")
                if health["tag"] != SUPPORTED_SERVICE_TAG:
                    raise _ServiceProbeFailure("unsupported_build")
                tag = SUPPORTED_SERVICE_TAG
                capabilities = await self._service_data("/api/v1/capabilities")
                auth = capabilities.get("websocket_auth")
                if isinstance(auth, dict) and auth.get("required") is False:
                    raise _ServiceProbeFailure("auth_not_enforced")
                messages = capabilities.get("message_types")
                if (capabilities.get("api_version") != "v1" or capabilities.get("message_transport") != "websocket"
                        or capabilities.get("websocket_path") != "/ws" or not isinstance(messages, list)
                        or "WebcastChatMessage" not in messages or not isinstance(auth, dict)
                        or auth.get("required") is not True or auth.get("scheme") != "bearer"
                        or auth.get("header") != "Authorization"):
                    raise _ServiceProbeFailure("unsupported_capabilities")
                anonymous_status, _ = await self._get("/api/v1/health", authenticated=False)
                if 200 <= anonymous_status < 300:
                    raise _ServiceProbeFailure("auth_not_enforced")
                if anonymous_status != 401:
                    raise _ServiceProbeFailure("unexpected_response")
                unreachable = "websocket_unreachable"
                await self._probe_websocket_route()
        except _ServiceProbeFailure as error:
            return ServiceProbe(str(error), tag)
        except (httpx.HTTPError, TimeoutError):
            return ServiceProbe(unreachable, tag)
        except httpx.InvalidURL:
            return ServiceProbe("unexpected_response", tag)
        return ServiceProbe("ready", tag)

    async def probe(self, live_id: str) -> RoomProbe:
        live_id = _room_key(live_id)
        try:
            status, raw = await self._get(f"/api/v1/rooms/{live_id}")
        except (httpx.HTTPError, TimeoutError):
            raise SourceUnavailable("douyinLive room probe failed") from None
        if status == 404:
            return RoomProbe("not_found", None, False)
        if status == 503:
            return RoomProbe("unknown", None, False)
        if status != 200 or raw is None:
            raise SourceUnavailable("douyinLive room probe was rejected")
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise SourceUnavailable("douyinLive room probe returned invalid JSON") from None
        data = body.get("data") if isinstance(body, dict) and body.get("ok") is True else None
        if not isinstance(data, dict) or data.get("live_id") != live_id:
            return RoomProbe("unknown", None, False)
        status = data.get("status")
        room_id = _numeric_id(data.get("room_id"))
        if status == "online" and room_id is not None and data.get("is_live") is True:
            return RoomProbe("online", room_id, True)
        return RoomProbe(status if status in ("offline", "account_no_room", "not_found") else "unknown", room_id, False)

    def _source_at(self, frame: dict, common: dict) -> datetime | None:
        if self._timestamp_unit is None:
            return None
        field = common.get("createTime") if self._timestamp_field == "common.createTime" else frame.get("eventTime")
        value = _numeric_id(field)
        return _source_time(value, self._timestamp_unit) if value is not None else None

    def parse_frame(self, raw: str | bytes, live_id: str, *, confirmed_platform_session_id: str | None = None,
                    freshness_since: datetime | None = None,
                    received_at: datetime | None = None,
                    timestamp_diagnostics: bool = False) -> RoomStatus | CommentCandidate | None:
        if not isinstance(raw, (str, bytes)) or len(raw) > MAX_FRAME_BYTES:
            return None
        try:
            if isinstance(raw, str) and len(raw.encode("utf-8")) > MAX_FRAME_BYTES:
                return None
            frame = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            return None
        if not isinstance(frame, dict):
            return None
        received = as_utc(received_at or utc_now())
        if frame.get("type") == "system" and frame.get("event") == "live_status":
            code = frame.get("code")
            if not isinstance(code, str) or code not in _STATUS_CODES:
                return None
            if frame.get("room_id") not in (None, "", live_id):
                return None
            return RoomStatus(code, _STATUS_CODES[code], live_id, received)
        if frame.get("method") != "WebcastChatMessage":
            return None
        content = frame.get("content")
        if not isinstance(content, str) or len(content) > MAX_COMMENT_LENGTH or "\0" in content or not content.strip():
            return None
        try:
            content.encode("utf-8")
        except UnicodeEncodeError:
            return None
        common = frame.get("common")
        common = common if isinstance(common, dict) else {}
        confirmed_id = _numeric_id(confirmed_platform_session_id)
        event_room = _numeric_id(common.get("roomId"))
        source_at = self._source_at(frame, common)
        explicit_room = confirmed_id is not None and event_room is not None
        fresh = (explicit_room and source_at is not None and freshness_since is not None
                 and as_utc(freshness_since) <= source_at <= received)
        timestamp_evidence = None
        if timestamp_diagnostics and event_room is not None and event_room == confirmed_id:
            timestamp_evidence = (_timestamp_evidence(common.get("createTime"), received),
                                  _timestamp_evidence(frame.get("eventTime"), received))
        candidate = CommentCandidate(content.strip(), _numeric_id(common.get("msgId")), source_at, received,
                                     event_room or confirmed_id, fresh, timestamp_evidence)
        if explicit_room and event_room != confirmed_id:
            # Halt the old session without treating a chat frame as HTTP confirmation of a new session.
            return RoomStatus("ROOM_STATUS_UNKNOWN", "unknown", live_id, received) if candidate.is_fresh_at(received) else None
        return candidate

    async def events(self, live_id: str, *, confirmed_platform_session_id: str | None = None,
                     freshness_since: datetime | None = None,
                     timestamp_diagnostics: bool = False) -> AsyncIterator[RoomStatus | CommentCandidate]:
        live_id = _room_key(live_id)
        since = max(as_utc(freshness_since), utc_now()) if freshness_since is not None else None
        status_confirmed = False
        boundary_lost = False
        try:
            async with connect(f"{self.ws_base_url}/{live_id}", additional_headers=self._headers,
                               open_timeout=self._timeout, close_timeout=self._close_timeout,
                               max_size=MAX_FRAME_BYTES, proxy=None) as stream:
                async for raw in stream:
                    event = self.parse_frame(raw, live_id, confirmed_platform_session_id=confirmed_platform_session_id,
                                             freshness_since=since if status_confirmed and not boundary_lost else None,
                                             received_at=utc_now(),
                                             timestamp_diagnostics=timestamp_diagnostics and status_confirmed and not boundary_lost)
                    if isinstance(event, RoomStatus):
                        status_confirmed = event.status == "online"
                        if not status_confirmed:
                            boundary_lost = True
                        yield event
                        if event.status == "not_found":
                            return
                    elif isinstance(event, CommentCandidate):
                        yield event
        except (OSError, TimeoutError, WebSocketException):
            raise SourceUnavailable("douyinLive WebSocket unavailable") from None
