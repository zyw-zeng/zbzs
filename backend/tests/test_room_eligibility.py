import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

from sqlalchemy import select

from app.db import iso, utc_now
from app.models import IdempotencyRecord, Room, RoomGrant
from app.security import opaque_digest
from test_audio_readiness import open_room
from test_foundation import call, client, login, onboard
from test_operations import admin_token
from test_worker import real_source_client


ELIGIBLE = "/rooms/eligible"


def get_data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def bind_room(client, token, key, request_key, **fields):
    return call(client, "POST", "/rooms", token, {"Idempotency-Key": request_key},
                json={"room_key": key, "label": "测试直播间", **fields})


def test_approved_unbound_rooms_are_scoped_pageable_and_consistent_across_clients(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, merchant = onboard(client, admin, "room_discovery")
    _, _, other = onboard(client, admin, "room_other")
    web = login(client, merchant["username"], merchant["initial_password"])["access_token"]
    android = login(client, merchant["username"], merchant["initial_password"], "android")["access_token"]
    other_web = login(client, other["username"], other["initial_password"])["access_token"]
    get_data(bind_room(client, web, "demo-room", "bind-demo"), 201)
    now = utc_now()
    expires = now + timedelta(days=2)
    workspace = merchant["workspace_id"]
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        foreign = RoomGrant(workspace_id=other["workspace_id"], room_key="foreign-only", valid_until=expires)
        db.add_all([
            RoomGrant(workspace_id=workspace, room_key="eligible-02", allow_playback=True),
            RoomGrant(workspace_id=workspace, room_key="eligible-01", valid_until=expires),
            RoomGrant(workspace_id=workspace, room_key="eligible-03", valid_until=expires, allow_playback=True),
            RoomGrant(workspace_id=workspace, room_key="excluded-expired", valid_until=now),
            RoomGrant(workspace_id=workspace, room_key="excluded-revoked", valid_until=expires, revoked_at=now),
            RoomGrant(workspace_id=workspace, room_key="excluded-platform", valid_until=expires, platform="other"),
            Room(workspace_id=workspace, room_key="eligible-02", label="不同来源", platform="other"),
            foreign,
        ])
        db.flush()
        foreign_ref = foreign.id

    expected = [
        {"room_key": "eligible-01", "valid_until": iso(expires), "allow_playback": False},
        {"room_key": "eligible-02", "valid_until": None, "allow_playback": True},
        {"room_key": "eligible-03", "valid_until": iso(expires), "allow_playback": True},
    ]
    assert get_data(call(client, "GET", ELIGIBLE, android)) == {"items": expected, "next_cursor": None}
    assert call(client, "GET", ELIGIBLE).status_code == 401
    assert call(client, "GET", ELIGIBLE, admin).status_code == 403
    assert call(client, "GET", ELIGIBLE, web, params={"limit": 101}).status_code == 422
    assert [item["room_key"] for item in get_data(call(client, "GET", ELIGIBLE, other_web))["items"]] == [
        "demo-room", "foreign-only",
    ]

    first = get_data(call(client, "GET", ELIGIBLE, web, params={"limit": 1}))
    assert first["items"] == expected[:1] and first["next_cursor"] == "eligible-01"
    remainder = get_data(call(client, "GET", ELIGIBLE, web, params={"limit": 2, "cursor": first["next_cursor"]}))
    assert remainder == {"items": expected[1:], "next_cursor": None}
    assert bind_room(client, web, "eligible-01", "foreign-reference", authorization_ref=foreign_ref).status_code == 403
    assert bind_room(client, web, "foreign-only", "foreign-room").status_code == 403

    bound_response = bind_room(client, android, "eligible-01", "bind-first")
    bound = get_data(bound_response, 201)
    assert bound_response.headers["Cache-Control"] == "private, no-store"
    assert bound["room_key"] == "eligible-01" and bound["authorized"]
    assert bound["allow_playback"] is False
    assert bound["authorization_window"] == {
        "account_valid_until": datetime.fromisoformat(merchant["valid_until"]).isoformat(),
        "room_valid_until": expires.isoformat(), "effective_valid_until": expires.isoformat(), "limiting_factor": "room",
    }
    duplicate = bind_room(client, web, "eligible-01", "bind-raced")
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "room_already_added"
    for token in (web, android):
        assert get_data(call(client, "GET", ELIGIBLE, token)) == {"items": expected[1:], "next_cursor": None}
        listed = call(client, "GET", "/rooms", token)
        assert listed.headers["Cache-Control"] == "private, no-store"
        assert bound in get_data(listed)["items"]

    with sessions.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace,
                                                     RoomGrant.room_key == "eligible-03"))
        grant.revoked_at = utc_now()
    stale = bind_room(client, android, "eligible-03", "bind-stale")
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "room_authorization_required"
    assert get_data(call(client, "GET", ELIGIBLE, web)) == {"items": expected[1:2], "next_cursor": None}

    with sessions.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace, RoomGrant.room_key == "eligible-01"))
        grant.revoked_at = utc_now()
    no_grant = next(item for item in get_data(call(client, "GET", "/rooms", web))["items"] if item["id"] == bound["id"])
    assert (no_grant["authorized"], no_grant["authorization_window"], no_grant["allow_playback"]) == (False, None, None)
    replay = bind_room(client, android, "eligible-01", "bind-first")
    assert get_data(replay, 201) == bound and replay.headers["Cache-Control"] == "private, no-store"


def test_preferred_room_changes_only_an_empty_default_and_keeps_legacy_replays(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "prefers_room")
    web = login(client, owner["username"], owner["initial_password"])["access_token"]
    android = login(client, owner["username"], owner["initial_password"], "android")["access_token"]
    initial = call(client, "GET", "/settings", web)
    before = call(client, "PATCH", "/settings", android, {"If-Match": initial.headers["ETag"]},
                  json={"reply_model_mode": "observe"})
    settings = get_data(before)
    assert settings["default_room_id"] is None
    sessions = client.app.state.session_factory
    now = utc_now()
    with sessions.begin() as db:
        db.add_all([
            RoomGrant(workspace_id=owner["workspace_id"], room_key="choose-first", allow_playback=False),
            RoomGrant(workspace_id=owner["workspace_id"], room_key="bind-second", allow_playback=True),
            RoomGrant(workspace_id=owner["workspace_id"], room_key="stale-room", valid_until=now + timedelta(days=1)),
        ])

    old = get_data(bind_room(client, web, "demo-room", "old-default-omitted"), 201)
    explicit_false = bind_room(client, web, "demo-room", "old-default-omitted", prefer_as_default=False)
    assert get_data(explicit_false, 201) == old and explicit_false.headers["Idempotency-Replayed"] == "true"
    assert bind_room(client, web, "demo-room", "old-default-omitted", prefer_as_default=True).status_code == 409
    with sessions() as db:
        record = db.scalar(select(IdempotencyRecord).where(IdempotencyRecord.key == "old-default-omitted"))
        legacy = {"room_key": "demo-room", "label": "测试直播间", "authorization_ref": None}
        assert record.digest == opaque_digest(json.dumps(legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False))

    assert bind_room(client, web, "choose-first", "nonboolean-preference", prefer_as_default="true").status_code == 422
    assert any(row["room_key"] == "stale-room" for row in get_data(call(client, "GET", ELIGIBLE, web))["items"])
    with sessions.begin() as db:
        stale = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == "stale-room"))
        stale.revoked_at = utc_now()
    unauthorized = bind_room(client, web, "stale-room", "preferred-stale", prefer_as_default=True)
    assert unauthorized.status_code == 403 and unauthorized.json()["error"]["code"] == "room_authorization_required"
    assert get_data(call(client, "GET", "/settings", android)) == settings

    preferred = bind_room(client, android, "choose-first", "choose-now", prefer_as_default=True)
    chosen = get_data(preferred, 201)
    assert set(chosen) == set(old) and chosen["allow_playback"] is False
    assert preferred.headers["Cache-Control"] == "private, no-store"
    current = call(client, "GET", "/settings", web)
    after = get_data(current)
    assert after["default_room_id"] == chosen["id"] and after["revision"] == settings["revision"] + 1
    assert datetime.fromisoformat(after["updated_at"]) > datetime.fromisoformat(settings["updated_at"])
    assert after["voice_profile_id"] == settings["voice_profile_id"] and after["reply_model_mode"] == "observe"
    assert current.headers["ETag"] != before.headers["ETag"]
    stale_write = call(client, "PATCH", "/settings", web, {"If-Match": before.headers["ETag"]},
                       json={"default_room_id": old["id"]})
    assert stale_write.status_code == 412 and stale_write.json()["error"]["code"] == "settings_version_conflict"

    duplicate = bind_room(client, android, "choose-first", "choose-now", prefer_as_default=True)
    assert get_data(duplicate, 201) == chosen and duplicate.headers["Idempotency-Replayed"] == "true"
    get_data(bind_room(client, web, "bind-second", "choose-second", prefer_as_default=True), 201)
    latest = call(client, "GET", "/settings", android)
    assert get_data(latest) == after and latest.headers["ETag"] == current.headers["ETag"]


def test_two_concurrent_preferred_rooms_bind_and_choose_only_one_default(real_source_client):
    client = real_source_client
    account, web, android, _ = open_room(client, admin_token(client), "room-default-race")
    before = get_data(call(client, "GET", "/settings", web))
    assert before["default_room_id"] is None
    room_keys = ("race-first", "race-second")
    with client.app.state.session_factory.begin() as db:
        db.add_all([RoomGrant(workspace_id=account["workspace_id"], room_key=key) for key in room_keys])

    opening = Barrier(2)

    def add(candidate):
        room_key, token = candidate
        opening.wait(timeout=5)
        return get_data(bind_room(client, token, room_key, room_key, prefer_as_default=True), 201)

    with ThreadPoolExecutor(2) as executor:
        added = list(executor.map(add, zip(room_keys, (web, android))))
    after = get_data(call(client, "GET", "/settings", android))
    assert after["default_room_id"] in {room["id"] for room in added}
    assert after["revision"] == before["revision"] + 1
    listed = get_data(call(client, "GET", "/rooms", web))["items"]
    assert all(room in listed for room in added)
