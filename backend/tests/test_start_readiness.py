from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import event, select

from app import start_readiness, worker
from app.adapters.douyinlive import DouyinLiveAdapter
from app.authorization_window import authorization_window
from app.db import iso, utc_now
from app.models import Entitlement, Installation, RoomGrant, VoiceProfile, WorkspaceSettings
from app.runtime_models import DeviceSignal, LiveSession, RuntimeWorker
from test_audio_readiness import open_room
from test_operations import admin_token
from test_runtime import data, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, real_source_client


def register_device(client, android):
    result = send(client, "POST", "/app/installations", android, {"installation_id": str(uuid4()), "label": "私有设备名称"})
    return data(result, 201)["id"]


def test_authorization_window_normalizes_utc_and_recognizes_a_matching_cutoff():
    room_limit = datetime(2030, 1, 2, tzinfo=timezone(timedelta(hours=8)))
    utc_limit = room_limit.astimezone(UTC)
    window = authorization_window(utc_limit.replace(tzinfo=None), room_limit)
    assert window.valid_until == utc_limit
    assert window.to_dict() == dict.fromkeys(
        ("account_valid_until", "room_valid_until", "effective_valid_until"), utc_limit.isoformat(),
    ) | {"limiting_factor": "both"}
    assert authorization_window(None, room_limit) is None


def test_start_readiness_is_read_only_and_scoped_to_android_room_and_installation(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "start-check-own")
    _, _, other, outsider_room = open_room(client, admin, "start-check-outside")
    installation = register_device(client, android)
    outside_installation = register_device(client, other)
    path = f"/app/rooms/{room}/start-readiness"
    query = f"?mode=attended&device_id={installation}&narration_enabled=true"

    async def unexpected_probe(*_args):
        raise AssertionError("Pre-start checks must not call the source provider")

    def reject_database_writes(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ")):
            raise AssertionError("Pre-start checks must not mutate the database")

    monkeypatch.setattr(DouyinLiveAdapter, "probe", unexpected_probe)
    engine = client.app.state.engine
    event.listen(engine, "before_cursor_execute", reject_database_writes)
    try:
        response = send(client, "GET", path + query, android)
        snapshot = data(response)
        assert {"private", "no-store"} <= {part.strip() for part in response.headers["Cache-Control"].split(",")}
        assert set(snapshot) == {"room_id", "mode", "as_of", "checks", "authorization_window"}
        assert snapshot["room_id"] == room and snapshot["mode"] == "attended" and snapshot["as_of"]
        assert snapshot["checks"] == {
            "room_authorization": "valid", "source": "configured", "timestamp": "configured", "worker": "offline",
            "tts": "not_configured", "voice": "ready", "device": "offline", "narration": "missing",
            "occupancy": "available",
        }
        cutoff = datetime.fromisoformat(owner["valid_until"]).isoformat()
        assert snapshot["authorization_window"] == {
            "account_valid_until": cutoff, "room_valid_until": None,
            "effective_valid_until": cutoff, "limiting_factor": "account",
        }
        assert "私有设备名称" not in response.text and "test-only-source-key" not in response.text
        assert send(client, "GET", path + query).status_code == 401
        assert send(client, "GET", path + query, web).status_code == 401
        assert send(client, "GET", path + query, admin).status_code == 403
        assert send(client, "GET", f"{path}?mode=attended&device_id={outside_installation}", android).status_code == 404
        assert send(client, "GET", f"/app/rooms/{outsider_room}/start-readiness?mode=shadow", android).status_code == 404
        assert send(client, "GET", path + "?mode=wrong", android).status_code == 422
        assert data(send(client, "GET", path + "?mode=attended", android))["checks"]["device"] == "unregistered"
    finally:
        event.remove(engine, "before_cursor_execute", reject_database_writes)


def test_start_readiness_reports_live_slots_without_leaking_another_scene(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, _, android, room = open_room(client, admin, "slot-owner")
    _, _, other, same_platform_room = open_room(client, admin, "slot-other")
    second_key = str(int(ROOM_KEY) + 1)
    data(send(client, "POST", f"/admin/users/{owner['id']}/room-grants", admin, {
        "room_key": second_key, "authorization_ref": "isolated-approval", "valid_until": "2099-12-31",
    }), 201)
    different_room = data(send(client, "POST", "/rooms", android, {
        "room_key": second_key, "label": "另一间获准直播间",
    }), 201)["id"]
    original, spare = (register_device(client, android) for _ in range(2))
    outsider_device = register_device(client, other)
    sessions = client.app.state.session_factory

    def create(token, room_id, device_id):
        return data(send(client, "POST", "/app/sessions", token, {
            "room_id": room_id, "device_id": device_id, "mode": "shadow",
        }), 201)["id"]

    def check(token, room_id, device_id, saved_id=None):
        query = f"?mode=shadow&device_id={device_id}"
        if saved_id is not None:
            query += f"&session_id={saved_id}"
        return send(client, "GET", f"/app/rooms/{room_id}/start-readiness{query}", token)

    def start(token, scene_id):
        return send(client, "POST", f"/app/sessions/{scene_id}/controls", token, {
            "action": "start", "expected_generation": 0,
        })

    scene = create(android, room, original)
    draft = create(other, same_platform_room, outsider_device)
    assert data(start(android, scene), 202)["status"] == "starting"
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    before = check(other, same_platform_room, outsider_device, draft)
    snapshot = data(before)
    assert snapshot["checks"]["room_authorization"] == "valid"
    rejected = start(other, draft)
    assert (rejected.status_code, rejected.json()["error"]["code"]) == (409, "live_conflict")
    assert snapshot["checks"].get("occupancy") == "room_busy"
    assert all(protected not in before.text for protected in (scene, owner["id"], owner["workspace_id"], original))
    assert data(check(android, room, spare))["checks"]["occupancy"] == "room_busy"
    assert data(check(android, different_room, original))["checks"]["occupancy"] == "device_busy"
    assert data(check(android, different_room, spare))["checks"]["occupancy"] == "available"
    assert check(other, same_platform_room, outsider_device, scene).status_code == 404
    assert check(android, room, spare, scene).status_code == 404

    paused = data(send(client, "POST", f"/app/sessions/{scene}/controls", android, {
        "action": "pause", "expected_generation": subscription.generation,
    }))
    assert paused["status"] == "paused"
    assert data(check(android, room, original, scene))["checks"]["occupancy"] == "available"
    assert data(check(android, room, original))["checks"]["occupancy"] == "room_busy"

    snapshot_time = utc_now()
    monkeypatch.setattr(start_readiness, "utc_now", lambda: snapshot_time)
    with sessions.begin() as db:
        old = db.get(LiveSession, scene)
        old.status = "stopping"
        old.lease_expires_at = snapshot_time + timedelta(seconds=1)
        old.transfer_ready_at = snapshot_time + timedelta(seconds=2)
    for seconds, expected in ((0, "room_busy"), (1, "room_busy"), (2, "available")):
        monkeypatch.setattr(start_readiness, "utc_now", lambda: snapshot_time + timedelta(seconds=seconds))
        assert data(check(other, same_platform_room, outsider_device))["checks"]["occupancy"] == expected
    with sessions() as db:
        assert db.get(LiveSession, scene).status == "stopping"


def test_authorization_plan_matches_web_and_android_boundaries(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "authorization-plan-own")
    _, other, _, other_room = open_room(client, admin, "authorization-plan-other")
    now = utc_now().replace(microsecond=0)
    cutoff = now + timedelta(hours=1)
    monkeypatch.setattr(start_readiness, "utc_now", lambda: now)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
        grant.valid_until = cutoff
        grant_id = grant.id

    web_plan = f"/rooms/{room}/authorization-plan"
    android_readiness = f"/app/rooms/{room}/start-readiness"

    def get_pair(mode, minutes):
        query = f"?mode={mode}&planned_minutes={minutes}"
        merchant = send(client, "GET", web_plan + query, web)
        readiness = send(client, "GET", android_readiness + query, android)
        merchant_result, readiness_result = data(merchant), data(readiness)
        assert merchant.headers["Cache-Control"] == readiness.headers["Cache-Control"] == "private, no-store"
        assert set(merchant_result) == {"room_id", "mode", "as_of", "authorization_window", "plan"}
        assert merchant_result == {key: readiness_result[key] for key in merchant_result}
        assert merchant_result["as_of"] == now.isoformat()
        return merchant_result

    async def unexpected_probe(*_args, **_kwargs):
        raise AssertionError("Authorization planning must not call the source")

    def reject_writes(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ")):
            raise AssertionError("Authorization planning must not write")

    monkeypatch.setattr(DouyinLiveAdapter, "probe", unexpected_probe)
    engine = client.app.state.engine
    event.listen(engine, "before_cursor_execute", reject_writes)
    try:
        for minutes, expected in ((59, "covered"), (60, "expires_by_plan_end"), (61, "expires_by_plan_end"),
                                  (2147483647, "expires_by_plan_end")):
            result = get_pair("attended", minutes)
            assert result["authorization_window"]["limiting_factor"] == "room"
            assert result["plan"] == {"minutes": minutes, "starts_at": iso(now),
                                      "ends_at": iso(now + timedelta(minutes=minutes)), "coverage": expected}
        query = "?mode=shadow&planned_minutes=5"
        assert send(client, "GET", web_plan + query).status_code == 401
        assert send(client, "GET", web_plan + query, admin).status_code == 403
        assert send(client, "GET", web_plan + query, other).status_code == 404
        assert send(client, "GET", f"/rooms/{other_room}/authorization-plan{query}", web).status_code == 404
        assert data(send(client, "GET", web_plan + query, android))["plan"]["coverage"] == "covered"
        assert send(client, "GET", web_plan + "?mode=shadow", web).status_code == 422
        assert "plan" not in data(send(client, "GET", android_readiness + "?mode=shadow", android))
        for bad in ("-1", "0", "2.5", "2147483648"):
            invalid = f"?mode=shadow&planned_minutes={bad}"
            assert send(client, "GET", web_plan + invalid, web).status_code == 422
            assert send(client, "GET", android_readiness + invalid, android).status_code == 422
    finally:
        event.remove(engine, "before_cursor_execute", reject_writes)

    with sessions.begin() as db:
        db.get(RoomGrant, grant_id).allow_playback = False
    blocked = get_pair("attended", 5)
    assert blocked["authorization_window"] is None and blocked["plan"]["coverage"] == "unavailable"
    assert get_pair("shadow", 5)["plan"]["coverage"] == "covered"
    with sessions.begin() as db:
        db.get(RoomGrant, grant_id).valid_until = now
    expired = get_pair("shadow", 5)
    assert expired["authorization_window"] is None and expired["plan"]["coverage"] == "unavailable"

    now = datetime.max.replace(tzinfo=UTC)
    for path, access in ((web_plan, web), (android_readiness, android)):
        response = send(client, "GET", path + "?mode=shadow&planned_minutes=1", access)
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_planned_minutes"


def test_authorization_plan_rechecks_account_expiry_at_the_snapshot_time(real_source_client, monkeypatch):
    client = real_source_client
    owner, web, android, room = open_room(client, admin_token(client), "authorization-plan-account-cutoff")
    cutoff = utc_now() + timedelta(minutes=10)
    with client.app.state.session_factory.begin() as db:
        entitlement = db.get(Entitlement, owner["workspace_id"])
        entitlement.valid_until = cutoff
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
        grant.valid_until = cutoff + timedelta(hours=1)

    # Authentication uses the live clock. The route snapshot models reaching the account cutoff afterward.
    snapshot_time = cutoff - timedelta(minutes=2)
    monkeypatch.setattr(start_readiness, "utc_now", lambda: snapshot_time)
    query = "?mode=attended&planned_minutes=1"
    plan_path = f"/rooms/{room}/authorization-plan{query}"
    readiness_path = f"/app/rooms/{room}/start-readiness{query}"
    before = data(send(client, "GET", plan_path, web))
    assert before["authorization_window"]["limiting_factor"] == "account"
    assert before["plan"]["coverage"] == "covered"

    for snapshot_time in (cutoff, cutoff + timedelta(microseconds=1)):
        plan = data(send(client, "GET", plan_path, web))
        readiness = data(send(client, "GET", readiness_path, android))
        assert plan["as_of"] == readiness["as_of"] == snapshot_time.isoformat()
        assert plan["authorization_window"] is None and readiness["authorization_window"] is None
        assert plan["plan"]["coverage"] == readiness["plan"]["coverage"] == "unavailable"
        assert readiness["checks"]["room_authorization"] == "missing"


def test_start_readiness_distinguishes_current_checks_and_shadow_from_attended(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, _, android, room = open_room(client, admin, "start-check-status")
    device = register_device(client, android)
    start = f"/app/rooms/{room}/start-readiness"
    attended = f"{start}?mode=attended&device_id={device}&narration_enabled=true"
    shadow = f"{start}?mode=shadow&device_id={device}&narration_enabled=true"
    state = client.app.state

    def checks(path=attended):
        return data(send(client, "GET", path, android))["checks"]

    def heartbeat(db, name, now, age, *, tts, stopped=False):
        db.add(RuntimeWorker(id=name, started_at=now - timedelta(minutes=2), seen_at=now - timedelta(seconds=age),
                             stopped_at=now if stopped else None, tts_configured=tts, model_configured=False))

    draft = send(client, "POST", "/narration", android, {
        "room_id": room, "label": "开场讲解", "lines": ["欢迎来到直播间。"], "interval_seconds": 30,
    })
    script_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/narration/{script_id}/publish", android, etag=draft.headers["ETag"]))
    now = utc_now()
    with state.session_factory.begin() as db:
        heartbeat(db, "worker-stale", now, 30, tts=True)
        heartbeat(db, "worker-future", now, -30, tts=True)
        heartbeat(db, "worker-stopped", now, 0, tts=True, stopped=True)
        heartbeat(db, "worker-running", now, 0, tts=False)
        db.add(DeviceSignal(device_id=device, workspace_id=owner["workspace_id"], connection_id="private-connection",
                            seen_at=now + timedelta(seconds=30), usb_ready=True, route="private-route"))
    current = checks()
    assert current["worker"] == "online" and current["tts"] == "not_configured"
    assert current["device"] == "offline" and current["narration"] == "ready"
    with state.session_factory.begin() as db:
        now = utc_now()
        heartbeat(db, "worker-tts", now, 0, tts=True)
        signal = db.get(DeviceSignal, device)
        signal.seen_at, signal.usb_ready = now, False
    current = checks()
    assert current["tts"] == "configured" and current["device"] == "usb_unready"
    with state.session_factory.begin() as db:
        db.get(DeviceSignal, device).usb_ready = True
        db.get(DeviceSignal, device).seen_at = utc_now()
        settings = db.get(WorkspaceSettings, owner["workspace_id"])
        db.get(VoiceProfile, settings.voice_profile_id).enabled = False
    current = checks()
    assert current["device"] == "usb_ready" and current["voice"] == "missing"

    with state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.allow_playback = False
        room_cutoff = grant.valid_until = utc_now() + timedelta(hours=1)
    assert checks()["room_authorization"] == "playback_forbidden"
    assert data(send(client, "GET", attended, android))["authorization_window"] is None
    shadow_checks = checks(shadow)
    assert shadow_checks == {
        "room_authorization": "valid", "source": "configured", "timestamp": "not_required", "worker": "online",
        "tts": "not_required", "voice": "not_required", "device": "not_required", "narration": "not_requested",
        "occupancy": "available",
    }
    assert data(send(client, "GET", shadow, android))["authorization_window"] == {
        "account_valid_until": datetime.fromisoformat(owner["valid_until"]).isoformat(),
        "room_valid_until": room_cutoff.isoformat(), "effective_valid_until": room_cutoff.isoformat(),
        "limiting_factor": "room",
    }
    with state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.revoked_at = utc_now()
        db.get(Installation, device).revoked_at = utc_now()
    current = checks(shadow)
    assert current["room_authorization"] == "missing" and current["device"] == "revoked" and current["occupancy"] == "not_checked"
    assert data(send(client, "GET", shadow, android))["authorization_window"] is None

    monkeypatch.setattr(state, "runtime_source", None)
    current = checks()
    assert current["source"] == current["timestamp"] == "missing"
    monkeypatch.setattr(state, "runtime_fixture", True)
    current = checks()
    assert current["source"] == "fixture"
    assert all(current[key] == "not_required" for key in ("timestamp", "worker", "tts"))
    assert current["voice"] == "missing" and current["narration"] == "ready"
    assert checks(attended.replace("narration_enabled=true", "narration_enabled=false"))["voice"] == "not_required"


def test_attended_ready_draft_requires_playback_permission_but_old_draft_can_end(real_source_client):
    client = real_source_client
    owner, _, android, room = open_room(client, admin_token(client), "start-draft-authorization")
    installation = register_device(client, android)
    draft = {"room_id": room, "device_id": installation, "mode": "attended"}
    created = data(send(client, "POST", "/app/sessions", android, draft, key="ready-draft-before-change"), 201)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.allow_playback = False
    denied = send(client, "POST", "/app/sessions", android, draft, key="new-attended-draft")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "room_authorization_required"
    with sessions() as db:
        assert db.scalars(select(LiveSession.id).where(LiveSession.workspace_id == owner["workspace_id"])).all() == [created["id"]]

    replayed = data(send(client, "POST", "/app/sessions", android, draft, key="ready-draft-before-change"), 201)
    assert replayed["id"] == created["id"] and replayed["status"] == "ready"
    controls = f"/app/sessions/{replayed['id']}/controls"
    start = send(client, "POST", controls, android, {"action": "start", "expected_generation": replayed["generation"]})
    assert start.status_code == 403 and start.json()["error"]["code"] == "room_authorization_required"
    ended = data(send(client, "POST", controls, android, {"action": "stop", "expected_generation": replayed["generation"]}), 202)
    assert ended["status"] == "ended"
    allowed = data(send(client, "POST", "/app/sessions", android, {**draft, "mode": "shadow"}), 201)
    assert allowed["status"] == "ready" and allowed["mode"] == "shadow"
