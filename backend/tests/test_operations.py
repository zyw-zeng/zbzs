from datetime import datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app import merchant, operations, pipeline, runtime, runtime_reports, runtime_stream, start_readiness, worker
from app.db import as_utc, utc_now
from app.models import Installation, RoomGrant
from app.runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackReceipt, PlaybackTask
from test_audio_readiness import open_room
from test_runtime import PREFIX, data, login, send
from test_worker import PLATFORM_SESSION_ID, provision, real_source_client


PATH = "/admin/operations"


def admin_token(client):
    return login(client, "platform-admin", "local-worker-admin-only", "web")


def test_operations_empty_and_admin_scoped(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    assert "admin:operations" in data(send(client, "GET", "/me", admin))["capabilities"]
    assert send(client, "GET", PATH).status_code == 401
    assert send(client, "GET", PATH + "?limit=101", admin).status_code == 422
    snapshot = data(send(client, "GET", PATH, admin))
    assert snapshot["as_of"]
    assert snapshot["source_mode"] == "configured"
    assert snapshot["workers"] == snapshot["sessions"] == []
    assert snapshot["summary"] == dict.fromkeys(
        ("active_sessions", "online_devices", "queue_waiting", "source_faults", "tts_faults", "device_faults"), 0,
    )
    assert snapshot["alerts"] == [{"code": "worker_not_online", "severity": "error", "count": 1}]

    account = data(send(client, "POST", "/admin/users", admin, {
        "username": "other-user", "workspace_name": "商户", "valid_until": "2099-12-31",
    }), 201)
    merchant = login(client, account["username"], account["initial_password"], "web")
    assert "admin:operations" not in data(send(client, "GET", "/me", merchant))["capabilities"]
    assert send(client, "GET", PATH, merchant).status_code == 403


def test_merchant_device_snapshot_uses_current_workspace_and_fresh_signal(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    primary, other = [data(send(client, "POST", "/admin/users", admin, {
        "username": name, "workspace_name": name, "valid_until": "2099-12-31",
    }), 201) for name in ("device-owner", "device-other")]
    web = login(client, primary["username"], primary["initial_password"], "web")
    android = login(client, primary["username"], primary["initial_password"], "android")
    other_web = login(client, other["username"], other["initial_password"], "web")
    now = utc_now()

    class SnapshotClock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(runtime_reports, "datetime", SnapshotClock)
    path = "/reports/device-status"
    assert send(client, "GET", path).status_code == 401
    assert send(client, "GET", path, admin).status_code == 403
    assert data(send(client, "GET", path, web)) == {
        "online_devices": 0, "usb_ready_devices": 0, "latest_online_at": None, "as_of": now.isoformat(),
    }

    with client.app.state.session_factory.begin() as db:
        for account, age, usb, revoked in (
            (primary, 1, True, False), (primary, 0, False, False),
            (primary, 4, True, False), (primary, 0, True, True), (primary, -1, True, False),
            (other, 1, True, False),
        ):
            installation = Installation(workspace_id=account["workspace_id"], user_id=account["id"],
                                        installation_id=str(uuid4()), label="private-device", revoked_at=now if revoked else None)
            db.add(installation)
            db.flush()
            db.add(DeviceSignal(device_id=installation.id, workspace_id=account["workspace_id"], connection_id=str(uuid4()),
                                seen_at=now - timedelta(seconds=age), usb_ready=usb, route="private-route"))

    for token in (web, android):
        response = send(client, "GET", path, token)
        assert data(response) == {
            "online_devices": 2, "usb_ready_devices": 1, "latest_online_at": now.isoformat(), "as_of": now.isoformat(),
        }
        assert "no-store" in response.headers["Cache-Control"]
    assert data(send(client, "GET", path, other_web))["online_devices"] == 1
    assert data(send(client, "GET", "/reports/summary?range_days=30", web))["online_devices"] == 2


def test_disconnecting_device_records_offline_without_overwriting_its_last_heartbeat(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    android, device, scene_id = provision(client)
    scene_path = f"/app/sessions/{scene_id}"
    room_id = data(send(client, "GET", scene_path, android))["room_id"]
    device_id = data(send(client, "GET", scene_path, android))["device_id"]
    sessions = client.app.state.session_factory
    clock = utc_now()
    reported = clock

    class SnapshotClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    for module in (runtime, runtime_stream, runtime_reports):
        monkeypatch.setattr(module, "datetime", SnapshotClock)
    for module in (pipeline, operations, merchant, start_readiness, worker):
        monkeypatch.setattr(module, "utc_now", lambda: clock)

    closed = Event()
    close_connection = runtime_stream.close_connection

    def track_close(*args):
        close_connection(*args)
        closed.set()

    monkeypatch.setattr(runtime_stream, "close_connection", track_close)

    def ops():
        snapshot = data(send(client, "GET", PATH, admin))
        return snapshot["summary"], next(item for item in snapshot["sessions"] if item["id"] == scene_id)

    def diagnostics():
        return data(send(client, "GET", scene_path + "/diagnostics", android))

    def installations():
        return data(send(client, "GET", "/app/installations", android))["items"][0]

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", scene_path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        source = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, source, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        summary, online = ops()
        assert summary["online_devices"] == 1 and online["device_state"] == "online"
        assert online["device_seen_at"] == diagnostics()["last_device_at"] == reported.isoformat()
        assert installations()["status"] == "online"
        clock += timedelta(seconds=1)
        stream.close()
        assert closed.wait(5)

    summary, offline = ops()
    assert summary["online_devices"] == 0 and offline["device_state"] == "stale" and not offline["usb_ready"]
    assert offline["status_reason_code"] == "device_disconnected"
    assert offline["device_seen_at"] == diagnostics()["last_device_at"] == reported.isoformat()
    merchant_scene = data(send(client, "GET", f"/reports/sessions/{scene_id}", android))
    assert merchant_scene["pipeline"]["last_device_at"] == reported.isoformat() and not merchant_scene["pipeline"]["usb_ready"]
    assert not merchant_scene["pipeline"]["playback"]["available"]
    assert installations()["status"] == "offline"
    assert data(send(client, "GET", "/reports/device-status", android))["online_devices"] == 0
    readiness = f"/app/rooms/{room_id}/start-readiness?mode=attended&device_id={device_id}"
    assert data(send(client, "GET", readiness, android))["checks"]["device"] == "offline"
    with sessions() as db:
        assert as_utc(db.get(DeviceSignal, device_id).seen_at) == reported

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {}})
        with pytest.raises(WebSocketDisconnect) as refused:
            stream.receive_json()
        assert refused.value.code == 4400
    assert installations()["status"] == "offline"
    with sessions() as db:
        assert as_utc(db.get(DeviceSignal, device_id).seen_at) == reported


def test_late_socket_cleanup_keeps_replacement_device_online(real_source_client, monkeypatch):
    client = real_source_client
    android, device, scene_id = provision(client)
    device_id = data(send(client, "GET", f"/app/sessions/{scene_id}", android))["device_id"]
    sessions = client.app.state.session_factory
    original_closing = Event()
    allow_cleanup = Event()
    original_finished = Event()
    close_connection = runtime_stream.close_connection

    def hold_original_cleanup(app, connection_id):
        if connection_id != original_id:
            return close_connection(app, connection_id)
        original_closing.set()
        assert allow_cleanup.wait(8)
        close_connection(app, connection_id)
        original_finished.set()

    monkeypatch.setattr(runtime_stream, "close_connection", hold_original_cleanup)
    headers = {"Authorization": f"Bearer {device}"}
    hello = {"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}}
    with client.websocket_connect(PREFIX + "/devices/stream", headers=headers) as original:
        original.send_json(hello)
        assert original.receive_json()["payload"]["status"] == "idle"
        with sessions() as db:
            original_id = db.get(DeviceSignal, device_id).connection_id
        original.close()
        try:
            assert original_closing.wait(5)
            with client.websocket_connect(PREFIX + "/devices/stream", headers=headers) as replacement:
                replacement.send_json(hello)
                assert replacement.receive_json()["payload"]["status"] == "idle"
                with sessions() as db:
                    signal = db.get(DeviceSignal, device_id)
                    replacement_id, replacement_seen_at = signal.connection_id, signal.seen_at
                    assert replacement_id and replacement_id != original_id
                allow_cleanup.set()
                assert original_finished.wait(5)
                with sessions() as db:
                    signal = db.get(DeviceSignal, device_id)
                    assert (signal.connection_id, signal.seen_at, signal.usb_ready) == (replacement_id, replacement_seen_at, True)
                replacement.send_json({**hello, "type": "heartbeat"})
                assert replacement.receive_json()["type"] == "heartbeat_ack"
                row = data(send(client, "GET", "/app/installations", android))["items"][0]
                assert row["status"] == "online" and row["usb_ready"]
        finally:
            allow_cleanup.set()


def test_operations_excludes_revoked_installation_before_old_socket_cleanup(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, web, android, room_id = open_room(client, admin, "ops-revoked-signal")
    sessions = client.app.state.session_factory

    def register(label):
        installation = data(send(client, "POST", "/app/installations", android,
                                 {"installation_id": str(uuid4()), "label": label}), 201)
        token = data(send(client, "POST", f"/app/installations/{installation['id']}/token", android))["device_token"]
        return installation["id"], token

    original_id, original_token = register("原设备")
    _, spare_token = register("备用设备")
    scene = data(send(client, "POST", "/app/sessions", android,
                      {"room_id": room_id, "device_id": original_id, "mode": "attended"}), 201)
    scene_id = scene["id"]
    stop_socket_checks = Event()
    resume_socket_checks = Event()
    tick = runtime_stream.tick

    def delayed_tick(app, token, *args, **kwargs):
        if token == original_token and stop_socket_checks.is_set():
            assert resume_socket_checks.wait(8)
        return tick(app, token, *args, **kwargs)

    monkeypatch.setattr(runtime_stream, "tick", delayed_tick)

    def connect(token):
        return client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {token}"})

    def scene_view(snapshot):
        return next(item for item in snapshot["sessions"] if item["id"] == scene_id)

    heartbeat = {"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "private-local-route"}}
    with connect(original_token) as original, connect(spare_token) as spare:
        for stream in (original, spare):
            stream.send_json({**heartbeat, "type": "hello"})
            assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", f"/app/sessions/{scene_id}/controls", android,
                  {"action": "start", "expected_generation": 0}), 202)
        assert original.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert original.receive_json()["payload"]["status"] == "active"
        original.send_json(heartbeat)
        spare.send_json(heartbeat)
        assert original.receive_json()["type"] == "lease"
        assert spare.receive_json()["type"] == "heartbeat_ack"
        before = data(send(client, "GET", PATH, admin))
        assert before["summary"]["online_devices"] == 2
        assert scene_view(before)["device_state"] == "online" and scene_view(before)["usb_ready"]

        stop_socket_checks.set()
        try:
            revoke = data(send(client, "POST", f"/app/installations/{original_id}/revoke", web, {"reason": "设备遗失"}))
            assert revoke["status"] == "revoked" and not revoke["usb_ready"]
            response = send(client, "GET", PATH, admin)
            after = data(response)
            assert after["summary"]["online_devices"] == data(send(client, "GET", "/reports/device-status", web))["online_devices"] == 1
            revoked_scene = scene_view(after)
            assert revoked_scene["status"] == "stopping" and revoked_scene["status_reason_code"] == "installation_revoked"
            assert revoked_scene["device_state"] == "revoked" and not revoked_scene["usb_ready"]
            assert not revoked_scene["playback_available"] and revoked_scene["lease_holder_code"] is None
            assert revoked_scene["device_seen_at"] == scene_view(before)["device_seen_at"]
            assert "private-local-route" not in response.text

            with sessions() as db:
                db.delete(db.get(DeviceSignal, original_id))
                db.commit()
            without_signal = scene_view(data(send(client, "GET", PATH, admin)))
            assert without_signal["device_state"] == "revoked" and not without_signal["usb_ready"]
            assert without_signal["device_seen_at"] is None
        finally:
            resume_socket_checks.set()


def test_operations_keeps_source_health_independent_of_comments_and_redacts_details(real_source_client, monkeypatch):
    from app.runtime_models import RuntimeWorker

    client = real_source_client
    admin = admin_token(client)
    _, device_token, session_id = provision(client)
    assert send(client, "GET", PATH, device_token).status_code == 401
    now = utc_now()
    monkeypatch.setattr(operations, "utc_now", lambda: now)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        row = db.get(LiveSession, session_id)
        row.status = "active"
        row.started_at = now - timedelta(minutes=1)
        row.platform_session_id = PLATFORM_SESSION_ID
        row.source_owner = str(uuid4())
        row.source_expires_at = now + timedelta(minutes=1)
        row.lease_id = "private-valid-lease"
        row.lease_expires_at = now + timedelta(minutes=1)
        db.add(DeviceSignal(device_id=row.device_id, workspace_id=row.workspace_id, connection_id=str(uuid4()),
                            seen_at=now - timedelta(seconds=5), usb_ready=True, route="private-device-route"))
        for worker_id, age, stopped in (("fresh", 0, None), ("stale", 10, None), ("stopped", 0, now)):
            db.add(RuntimeWorker(id=worker_id, started_at=now - timedelta(minutes=1),
                                 seen_at=now - timedelta(seconds=age), stopped_at=stopped,
                                 tts_configured=True, model_configured=False))

        for status, age, generation in (("queued", 5, 0), ("playing", 1, 0), ("ready", 0, 1)):
            origin = CommentEvent(id=str(uuid4()), session_id=row.id, text="private-comment-content", source="narration",
                                  received_at=now, decision="queued")
            db.add(origin)
            db.flush()
            task = PlaybackTask(id=str(uuid4()), session_id=row.id, comment_id=origin.id, kind="narration", status=status,
                                generation=generation, answer="private-playback-copy", faq_revision=1, config_revision=1,
                                expires_at=now + timedelta(minutes=1), created_at=now - timedelta(seconds=age),
                                audio_sha256="", audio_size=0, duration_ms=0)
            db.add(task)
            if status == "playing":
                db.flush()
                db.add(PlaybackReceipt(event_id=str(uuid4()), task_id=task.id, device_id=row.device_id,
                                       ack_seq=1, status="playing", received_at=now))

        for code, age in (("device_playback_failed", 6), ("source_unavailable", 4), ("tts_audio_too_long", 1),
                          ("source_disconnected", 901), ("https://private.example/error", 0)):
            db.add(LiveIncident(id=str(uuid4()), session_id=row.id, code=code, occurred_at=now - timedelta(seconds=age)))

    response = send(client, "GET", PATH + "?limit=1", admin)
    snapshot = data(response)
    scene, = snapshot["sessions"]
    assert scene["id"] == session_id and scene["workspace_name"] == "评论联调" and scene["room_label"] == "测试房间"
    assert scene["source_state"] == "connected" and scene["last_comment_at"] is None
    assert scene["device_state"] == "stale" and scene["device_seen_at"] is not None and scene["usb_ready"] is False
    assert scene["source_lease_expires_at"] and scene["lease_expires_at"]
    assert scene["pending_tasks"] == 1 and scene["oldest_task_age_seconds"] >= 5
    assert scene["current_task_kind"] is None and scene["current_task_status"] is None
    assert not scene["playback_available"] and scene["lease_holder_code"] is None
    assert scene["last_receipt_at"] and scene["last_fault_at"] and scene["last_fault_code"] == "tts_audio_too_long"
    assert {item["id"]: item["status"] for item in snapshot["workers"]} == {
        "fresh": "online", "stale": "stale", "stopped": "stopped",
    }
    assert all(item["tts_configured"] and not item["model_configured"] for item in snapshot["workers"])
    assert snapshot["summary"] == {"active_sessions": 1, "online_devices": 0, "queue_waiting": 1,
                                   "device_faults": 1, "source_faults": 1, "tts_faults": 1}
    assert {item["code"] for item in snapshot["alerts"]} == {"source_faults", "tts_faults", "device_faults"}
    for token in ("private-", "private.example", "test-only-source-key", "platform_session_id", "connection_id"):
        assert token not in response.text

    for gate in ("eligible", "usb", "source", "grant", "future", "disconnected"):
        with sessions.begin() as db:
            row = db.get(LiveSession, session_id)
            signal = db.get(DeviceSignal, row.device_id)
            grant = db.scalars(select(RoomGrant).where(RoomGrant.workspace_id == row.workspace_id)).one()
            row.source_expires_at = now if gate == "source" else now + timedelta(minutes=1)
            signal.usb_ready = gate != "usb"
            signal.seen_at = now + timedelta(seconds=(1 if gate == "future" else 0))
            if gate == "disconnected":
                signal.connection_id = ""
            grant.allow_playback = gate != "grant"
            device_code = row.device_id[-8:]
        snapshot = data(send(client, "GET", PATH, admin))
        scene, = snapshot["sessions"]
        assert scene["playback_available"] is (gate == "eligible")
        assert (scene["current_task_kind"], scene["current_task_status"], scene["lease_holder_code"]) == (
            ("narration", "playing", device_code) if gate == "eligible" else (None, None, None)
        )
        assert scene["status"] == "active" and scene["pending_tasks"] == 1 and scene["last_receipt_at"]
        assert scene["lease_expires_at"] and scene["source_lease_expires_at"]
        if gate == "usb":
            assert scene["device_state"] == "online" and not scene["usb_ready"]
        if gate == "source":
            assert scene["source_state"] == "expired"
        if gate in {"future", "disconnected"}:
            assert scene["device_state"] == "stale" and not scene["usb_ready"]
            assert snapshot["summary"]["online_devices"] == 0

    with sessions.begin() as db:
        row = db.get(LiveSession, session_id)
        row.source_expires_at = now - timedelta(seconds=1)
        db.add(CommentEvent(id=str(uuid4()), session_id=row.id, source="douyinlive", received_at=now,
                            text="private-real-comment", decision="shadow"))
    scene, = data(send(client, "GET", PATH, admin))["sessions"]
    assert scene["source_state"] == "expired" and scene["last_comment_at"] is not None
