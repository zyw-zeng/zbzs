from datetime import timedelta
from uuid import uuid4

from sqlalchemy import event, select

from app.adapters.douyinlive import DouyinLiveAdapter
from app.db import utc_now
from app.models import Installation, RoomGrant, VoiceProfile, WorkspaceSettings
from app.runtime_models import DeviceSignal, RuntimeWorker
from test_audio_readiness import open_room
from test_operations import admin_token
from test_runtime import data, send
from test_worker import ROOM_KEY, real_source_client


def register_device(client, android):
    result = send(client, "POST", "/app/installations", android, {"installation_id": str(uuid4()), "label": "私有设备名称"})
    return data(result, 201)["id"]


def test_start_readiness_is_read_only_and_scoped_to_android_room_and_installation(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, web, android, room = open_room(client, admin, "start-check-own")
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
        assert set(snapshot) == {"room_id", "mode", "as_of", "checks"}
        assert snapshot["room_id"] == room and snapshot["mode"] == "attended" and snapshot["as_of"]
        assert snapshot["checks"] == {
            "room_authorization": "valid", "source": "configured", "timestamp": "configured", "worker": "offline",
            "tts": "not_configured", "voice": "ready", "device": "offline", "narration": "missing",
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
    assert checks()["room_authorization"] == "playback_forbidden"
    shadow_checks = checks(shadow)
    assert shadow_checks == {
        "room_authorization": "valid", "source": "configured", "timestamp": "not_required", "worker": "online",
        "tts": "not_required", "voice": "not_required", "device": "not_required", "narration": "not_requested",
    }
    with state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.revoked_at = utc_now()
        db.get(Installation, device).revoked_at = utc_now()
    current = checks(shadow)
    assert current["room_authorization"] == "missing" and current["device"] == "revoked"

    monkeypatch.setattr(state, "runtime_source", None)
    current = checks()
    assert current["source"] == current["timestamp"] == "missing"
    monkeypatch.setattr(state, "runtime_fixture", True)
    current = checks()
    assert current["source"] == "fixture"
    assert all(current[key] == "not_required" for key in ("timestamp", "worker", "tts"))
    assert current["voice"] == "missing" and current["narration"] == "ready"
    assert checks(attended.replace("narration_enabled=true", "narration_enabled=false"))["voice"] == "not_required"
