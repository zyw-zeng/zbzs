import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from sqlalchemy import func, select

from app import room_source_check
from app.adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomProbe, RoomStatus
from app.db import utc_now
from app.models import RoomGrant
from app.runtime_models import CommentEvent, LiveSession, PlaybackTask
from test_audio_readiness import open_room
from test_runtime import PREFIX, data, login, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, real_source_client


def test_source_check_verifies_recent_comment_without_creating_live_work(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, _, room_id = open_room(client, admin, "source-check-owner")
    _, outsider, _, _ = open_room(client, admin, "source-check-other")
    path = f"/rooms/{room_id}/source-check"
    calls = []
    closed = False

    async def probe(_adapter, room_key):
        calls.append(room_key)
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(_adapter, room_key, *, confirmed_platform_session_id, freshness_since):
        nonlocal closed
        assert room_key == ROOM_KEY and confirmed_platform_session_id == PLATFORM_SESSION_ID
        now = utc_now()
        assert freshness_since <= now
        try:
            yield CommentCandidate("comment before status confirmation", "1", now, now, PLATFORM_SESSION_ID, True)
            yield RoomStatus("ROOM_ONLINE", "online", room_key, now)
            yield CommentCandidate("old-observation", "2", now - timedelta(minutes=1), now, PLATFORM_SESSION_ID, False)
            yield CommentCandidate("private-observation", "3", now, now, PLATFORM_SESSION_ID, True)
        finally:
            closed = True

    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)
    assert send(client, "POST", path, payload={}).status_code == 401
    assert send(client, "POST", path, admin, {}).status_code == 403
    assert send(client, "POST", path, outsider, {}).status_code == 404
    assert calls == []

    response = send(client, "POST", path, web, {})
    outcome = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert set(outcome) == {"room_id", "as_of", "observation_seconds", "source_probe", "source_observation", "observation"}
    assert outcome["room_id"] == room_id and outcome["observation_seconds"] == 10
    assert outcome["source_probe"] == "online" and outcome["source_observation"] == "received"
    assert set(outcome["observation"]) == {"received_at", "source_at", "fresh_comment"}
    assert outcome["observation"]["received_at"] == outcome["observation"]["source_at"]
    assert outcome["observation"]["fresh_comment"] is True
    for value in ("private-observation", "old-observation", "test-only-source-key", PLATFORM_SESSION_ID):
        assert value not in response.text
    assert calls == [ROOM_KEY] and closed
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        for model in (LiveSession, CommentEvent, PlaybackTask):
            assert db.scalar(select(func.count()).select_from(model)) == 0
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
        grant.revoked_at = utc_now()
    assert send(client, "POST", path, web, {}).status_code == 403
    assert calls == [ROOM_KEY]


def test_source_check_remains_bounded_and_rechecks_authorization_before_responding(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room_id = open_room(client, admin, "source-check-revoked")
    path = f"/rooms/{room_id}/source-check"
    entered, release = Event(), Event()

    async def probe(_adapter, room_key):
        assert room_key == ROOM_KEY
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(_adapter, room_key, **_options):
        yield RoomStatus("ROOM_ONLINE", "online", room_key, utc_now())
        entered.set()
        assert await asyncio.to_thread(release.wait, 7)
        now = utc_now()
        yield CommentCandidate("private-observation", "1", now, now, PLATFORM_SESSION_ID, True)

    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(send, client, "POST", path, android, {})
        try:
            assert entered.wait(6)
            duplicate = send(client, "POST", path, web, {})
            assert duplicate.status_code == 429
            assert duplicate.json()["error"]["code"] == "room_source_check_limited"
            with client.app.state.session_factory.begin() as db:
                grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
                grant.revoked_at = utc_now()
        finally:
            release.set()
        response = pending.result(timeout=5)
    assert response.status_code == 403 and "private-observation" not in response.text


def test_source_check_closes_idle_stream_at_room_authorization_deadline(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, _, room_id = open_room(client, admin, "source-check-expiring")
    path = f"/rooms/{room_id}/source-check"
    entered, closed = Event(), Event()

    async def probe(_adapter, room_key):
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(_adapter, room_key, **_options):
        try:
            yield RoomStatus("ROOM_ONLINE", "online", room_key, utc_now())
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)
    monkeypatch.setattr(room_source_check, "OBSERVATION_SECONDS", 4)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with client.app.state.session_factory.begin() as db:
            grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
            grant.valid_until = utc_now() + timedelta(seconds=1)
        pending = pool.submit(send, client, "POST", path, web, {})
        assert entered.wait(1), "the authorized stream did not start"
        assert closed.wait(2), "the idle stream remained open past the grant deadline"
        response = pending.result(timeout=2)
    assert response.status_code == 403 and response.json()["error"]["code"] == "room_authorization_required"


def test_source_check_releases_subscription_and_slot_when_client_disconnects(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, _, room_id = open_room(client, admin, "source-check-disconnected")
    next_key = str(int(ROOM_KEY) + 1)
    data(send(client, "POST", f"/admin/users/{owner['id']}/room-grants", admin, {
        "room_key": next_key, "authorization_ref": "isolated-approval", "valid_until": "2099-12-31",
    }), 201)
    next_room = data(send(client, "POST", "/rooms", web, {"room_key": next_key, "label": "另一间获准直播间"}), 201)
    path, next_path = (f"/rooms/{key}/source-check" for key in (room_id, next_room["id"]))
    entered, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def probe(_adapter, _room_key):
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(_adapter, room_key, **_options):
        yield RoomStatus("ROOM_ONLINE", "online", room_key, utc_now())
        if room_key == ROOM_KEY:
            entered.set()
            try:
                await release.wait()
            finally:
                closed.set()
        now = utc_now()
        yield CommentCandidate("isolated observation", "1", now, now, PLATFORM_SESSION_ID, True)

    monkeypatch.setattr(room_source_check, "MAX_ACTIVE_CHECKS", 1)
    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)

    async def disconnected_request():
        messages = asyncio.Queue()
        messages.put_nowait({"type": "http.request", "body": b"{}", "more_body": False})
        scope = {"type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": PREFIX + path, "query_string": b"", "root_path": "",
                 "headers": [(b"authorization", f"Bearer {web}".encode())]}

        async def discard(_message):
            pass

        active = asyncio.create_task(client.app(scope, messages.get, discard))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            blocked = await asyncio.to_thread(send, client, "POST", next_path, web, {})
            assert blocked.status_code == 429
            messages.put_nowait({"type": "http.disconnect"})
            await asyncio.wait_for(closed.wait(), 2)
        finally:
            release.set()
            await asyncio.wait_for(active, 3)

    asyncio.run(disconnected_request())
    assert data(send(client, "POST", next_path, web, {}))["source_observation"] == "received"
    assert send(client, "POST", path, web, {}).status_code == 429


@pytest.mark.parametrize(("result", "expected_probe", "expected_observation"), [
    ("offline", "offline", "not_checked"),
    ("empty", "online", "no_comment"),
    ("unverified", "online", "unverified_comment"),
    ("missing_config", "not_configured", "not_checked"),
    ("fixture", "fixture", "not_checked"),
])
def test_source_check_distinguishes_room_state_from_comment_evidence(
    real_source_client, monkeypatch, result, expected_probe, expected_observation,
):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, _, android, room_id = open_room(client, admin, "source-check-result")
    path = f"/rooms/{room_id}/source-check"
    calls = []

    if result == "missing_config":
        client.app.state.runtime_source = None
    if result == "fixture":
        client.app.state.runtime_fixture = True

    async def probe(_adapter, _room_key):
        calls.append("http")
        if result == "offline":
            return RoomProbe("offline", None, False)
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(_adapter, room_key, **_options):
        calls.append("ws")
        yield RoomStatus("ROOM_ONLINE", "online", room_key, utc_now())
        if result == "unverified":
            yield CommentCandidate("unverified comment", "1", None, utc_now(), PLATFORM_SESSION_ID, False)
        raise TimeoutError

    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)
    assert send(client, "POST", path, android, {"room_key": ROOM_KEY}).status_code == 422
    outcome = data(send(client, "POST", path, android, {}))
    assert (outcome["source_probe"], outcome["source_observation"]) == (expected_probe, expected_observation)
    if result == "unverified":
        assert outcome["observation"]["fresh_comment"] is False
        assert outcome["observation"]["source_at"] is None and outcome["observation"]["received_at"]
    else:
        assert outcome["observation"] is None
    assert calls == (["http", "ws"] if expected_probe == "online" else ["http"] if result == "offline" else [])
