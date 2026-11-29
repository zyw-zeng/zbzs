from contextlib import ExitStack
from datetime import datetime, timedelta
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import runtime, runtime_stream, start_readiness, worker
from app.config import Settings
from app.db import as_utc, reserve_sqlite_writer, utc_now
from app.main import create_app
from app.models import AuditEvent, AuthSession
from app.runtime_models import DeviceSignal, LiveSession, PlaybackTask
from test_runtime import PREFIX, data, login, send
from test_worker import PLATFORM_SESSION_ID, candidate, provision, real_source_client


@pytest.fixture
def transfer_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    settings = Settings(
        dev_mode=True, demo_grants=True, fixture_source=True,
        database_url="sqlite+pysqlite:///" + (tmp_path / "transfer.sqlite3").as_posix(),
        signing_key="test-transfer-signing-key-local-only",
        bootstrap_admin_username="platform-admin", bootstrap_admin_password="local-transfer-admin-only",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def register(client, android, label):
    device_id = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": label,
    }), 201)["id"]
    token = data(send(client, "POST", f"/app/installations/{device_id}/token", android))["device_token"]
    return device_id, token


def connect(client, token):
    return client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {token}"})


def sync_usb(stream, *, hello=False):
    stream.send_json({"v": 1, "type": "hello" if hello else "heartbeat",
                      "payload": {"usb_ready": True, "route": "USB"}})
    return stream.receive_json()


def acknowledge(stream, task, *states):
    identity = {key: task[key] for key in ("session_id", "task_id", "generation", "lease_id")}
    for sequence, status in enumerate(states, 1):
        stream.send_json({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                          "ack_seq": sequence, "payload": {"status": status}})


def test_transfer_releases_destination_after_previous_stop_deadline(real_source_client, monkeypatch):
    client = real_source_client
    android, original_token, original_id = provision(client)
    sessions = client.app.state.session_factory
    with sessions() as db:
        owner = db.get(LiveSession, original_id).user_id
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    second_key = "106000138"
    data(send(client, "POST", f"/admin/users/{owner}/room-grants", admin, {
        "room_key": second_key, "authorization_ref": "LOCAL-TRANSFER-WINDOW", "valid_until": "2099-12-31",
        "allow_playback": True,
    }), 201)
    room = data(send(client, "POST", "/rooms", android, {"room_key": second_key, "label": "已停止的直播间"}), 201)["id"]
    backup_id, backup_token = register(client, android, "备用设备")
    previous = data(send(client, "POST", "/app/sessions", android,
                         {"room_id": room, "device_id": backup_id, "mode": "attended"}), 201)["id"]
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    for module in (runtime, runtime_stream):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    for module in (worker, start_readiness):
        monkeypatch.setattr(module, "utc_now", lambda: clock)

    hold = Event()
    waiting = Event()
    release = Event()
    tick = runtime_stream.tick

    def hold_backup_tick(app, token, *args, **kwargs):
        if token == backup_token and hold.is_set():
            waiting.set()
            assert release.wait(10)
        return tick(app, token, *args, **kwargs)

    monkeypatch.setattr(runtime_stream, "tick", hold_backup_tick)

    def control(scene_id, action, generation):
        return send(client, "POST", f"/app/sessions/{scene_id}/controls", android,
                    {"action": action, "expected_generation": generation})

    def activate(scene_id, stream):
        assert sync_usb(stream, hello=True)["payload"]["status"] == "idle"
        data(control(scene_id, "start", 0), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert subscription.session_id == scene_id
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        return subscription.generation

    with ExitStack() as devices:
        backup = devices.enter_context(connect(client, backup_token))
        previous_generation = activate(previous, backup)
        stopping = data(control(previous, "stop", previous_generation), 202)
        assert stopping["status"] == "stopping" and backup.receive_json()["payload"]["status"] == "stopping"
        with sessions() as db:
            deadline = as_utc(db.get(LiveSession, previous).lease_expires_at)
        clock = deadline - timedelta(seconds=1)
        assert sync_usb(backup)["type"] == "heartbeat_ack"
        original = devices.enter_context(connect(client, original_token))
        generation = activate(original_id, original)
        command = {"device_id": backup_id, "expected_generation": generation}
        transfer = f"/app/sessions/{original_id}/device-transfer"
        readiness = f"/app/rooms/{room}/start-readiness?mode=attended&device_id={backup_id}"

        hold.set()
        try:
            assert waiting.wait(4)
            clock = deadline - timedelta(milliseconds=1)
            before = send(client, "POST", transfer, android, command, key="transfer-after-lease")
            assert before.status_code == 409 and before.json()["error"]["code"] == "device_busy"
            clock = deadline
            checks = data(send(client, "GET", readiness, android))["checks"]
            assert checks["device"] == "usb_ready" and checks["occupancy"] == "available"
            with sessions() as db:
                assert db.get(LiveSession, previous).status == "stopping"
            moved = data(send(client, "POST", transfer, android, command, key="transfer-after-lease"))
            assert (moved["status"], moved["device_id"], moved["generation"]) == ("paused", backup_id, generation + 1)
            with sessions() as db:
                ended = db.get(LiveSession, previous)
                assert (ended.status, ended.stop_confirmation, as_utc(ended.ended_at)) == ("ended", "lease_expired", deadline)
        finally:
            release.set()
        assert backup.receive_json()["payload"]["status"] == "paused"
        assert original.receive_json()["type"] == "cancel"


def test_same_scene_transfer_fences_old_device_and_preserves_delivery_history(transfer_client):
    client = transfer_client
    admin = login(client, "platform-admin", "local-transfer-admin-only", "web")
    owner = data(send(client, "POST", "/admin/users", admin, {
        "username": "transfer-owner", "workspace_name": "转移联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, owner["username"], owner["initial_password"], "web")
    old_android = login(client, owner["username"], owner["initial_password"], "android")
    backup_android = login(client, owner["username"], owner["initial_password"], "android")
    other = data(send(client, "POST", "/admin/users", admin, {
        "username": "unrelated-transfer", "workspace_name": "其他商户", "valid_until": "2099-12-31",
    }), 201)
    other_android = login(client, other["username"], other["initial_password"], "android")
    old_id, old_token = register(client, old_android, "原设备")
    backup_id, backup_token = register(client, backup_android, "备用设备")
    other_id, _ = register(client, other_android, "其他商户设备")
    room_id = data(send(client, "POST", "/rooms", web, {"room_key": "demo-room", "label": "转移联调房间"}), 201)["id"]
    first_question, second_question = "能折叠吗", "怎样摆放"
    for question, answer in ((first_question, "可以。"), (second_question, "请平放。")):
        draft = send(client, "POST", "/faq", web, {"room_id": room_id, "question": question, "answer": answer})
        faq_id = data(draft, 201)["id"]
        data(send(client, "POST", f"/faq/{faq_id}/publish", web, etag=draft.headers["ETag"]))
    created = data(send(client, "POST", "/app/sessions", old_android, {
        "room_id": room_id, "device_id": old_id, "mode": "attended",
    }), 201)
    session_id = created["id"]
    path = f"/app/sessions/{session_id}"
    controls = path + "/controls"
    transfer = path + "/device-transfer"
    discover = "/app/sessions/transferable?device_id="
    sessions = client.app.state.session_factory

    with connect(client, old_token) as old:
        assert sync_usb(old, hello=True)["payload"]["status"] == "idle"
        started = data(send(client, "POST", controls, old_android, {"action": "start", "expected_generation": 0}), 202)
        assert old.receive_json()["payload"]["status"] == "active"
        generation = started["generation"]
        payload = {"device_id": backup_id, "expected_generation": generation}
        before_usb = send(client, "POST", transfer, backup_android, payload)
        assert before_usb.status_code == 409 and before_usb.json()["error"]["code"] == "device_route_unavailable"
        assert send(client, "POST", transfer, other_android, {"device_id": other_id, "expected_generation": generation}).status_code == 404
        assert send(client, "POST", transfer, web, payload).status_code == 401
        assert data(send(client, "GET", discover + other_id, other_android))["items"] == []

        data(send(client, "POST", path + "/fixture-comments", old_android, {"text": first_question}))
        completed = old.receive_json()
        assert completed["type"] == "play"
        acknowledge(old, completed, "accepted", "playing", "completed")
        assert sync_usb(old)["type"] == "lease"
        data(send(client, "POST", path + "/fixture-comments", old_android, {"text": second_question}))
        interrupted = old.receive_json()
        assert interrupted["type"] == "play"
        media = f"/devices/media/{interrupted['task_id']}?task_id={interrupted['task_id']}"
        assert send(client, "GET", media, old_token).status_code == 200

        with connect(client, backup_token) as backup:
            assert sync_usb(backup, hello=True)["payload"]["status"] == "idle"
            choices = data(send(client, "GET", discover + backup_id, backup_android))["items"]
            assert [(choice["id"], choice["generation"]) for choice in choices] == [(session_id, generation)]
            wrong_generation = {**payload, "expected_generation": generation + 1}
            conflict = send(client, "POST", transfer, backup_android, wrong_generation)
            assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "generation_conflict"

            moved = data(send(client, "POST", transfer, backup_android, payload, key="transfer-once"))
            assert moved["id"] == session_id and moved["device_id"] == backup_id
            assert moved["platform_session_id"] == started["platform_session_id"] and moved["started_at"] == started["started_at"]
            assert moved["status"] == "paused" and moved["generation"] == generation + 1
            assert datetime.fromisoformat(moved["transfer_ready_at"]) > utc_now()
            assert data(send(client, "POST", transfer, backup_android, payload, key="transfer-once"))["generation"] == moved["generation"]
            assert send(client, "POST", transfer, backup_android, wrong_generation, key="transfer-once").status_code == 409

            cancelled = old.receive_json()
            assert cancelled["type"] == "cancel" and cancelled["lease_id"] is None and cancelled["payload"]["status"] == "idle"
            assert backup.receive_json()["payload"]["status"] == "paused"
            assert send(client, "GET", media, old_token).status_code == send(client, "GET", media, backup_token).status_code == 404
            acknowledge(old, interrupted, "accepted", "playing", "completed")
            assert sync_usb(old)["type"] == "heartbeat_ack"

            resume = {"action": "resume", "expected_generation": moved["generation"]}
            blocked = send(client, "POST", controls, backup_android, resume)
            assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "device_transfer_wait"
            old_control = send(client, "POST", controls, old_android, resume)
            assert old_control.status_code == 409 and old_control.json()["error"]["code"] == "session_controller_changed"
            with sessions.begin() as db:
                reserve_sqlite_writer(db)
                old_task, stopped_task = (db.get(PlaybackTask, item["task_id"]) for item in (completed, interrupted))
                assert old_task.status == "completed" and stopped_task.status == "stopped"
                assert old_task.delivery_device_id == stopped_task.delivery_device_id == old_id
                audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "session_device_transferred")).one()
                assert audit.changes == {"session_id": session_id, "previous_device_id": old_id,
                                         "device_id": backup_id, "generation": moved["generation"]}
                db.get(LiveSession, session_id).transfer_ready_at = utc_now() - timedelta(seconds=1)

            report = data(send(client, "GET", f"/reports/sessions/{session_id}", web))
            assert report["device_id"] == backup_id and report["reply_count"] == 1
            traces = {trace["task_id"]: trace for trace in report["pipeline"]["traces"]}
            assert traces[completed["task_id"]]["completed_at"]
            assert traces[interrupted["task_id"]]["completed_at"] is None
            assert len(report["device_transfers"]) == 1 and report["device_transfers"][0]["occurred_at"]
            assert report["incidents"] == [] and report["incident_count"] == 0
            overview = data(send(client, "GET", "/reports/summary", web))
            assert overview["session_count"] == 1 and overview["incident_session_count"] == 0

            assert sync_usb(backup)["type"] == "heartbeat_ack"
            resumed = data(send(client, "POST", controls, backup_android, resume))
            assert resumed["id"] == session_id and resumed["generation"] > moved["generation"]
            assert backup.receive_json()["payload"]["status"] == "active"
            data(send(client, "POST", path + "/fixture-comments", backup_android, {"text": first_question}))
            task = backup.receive_json()
            assert task["type"] == "play" and task["generation"] == resumed["generation"]
            assert task["task_id"] not in {completed["task_id"], interrupted["task_id"]}
            with sessions() as db:
                assert db.get(PlaybackTask, task["task_id"]).delivery_device_id == backup_id
            assert data(send(client, "GET", f"/app/sessions/current?device_id={old_id}", old_android)) is None

        offline = data(send(client, "GET", path, old_android))
        assert offline["status"] == "paused" and offline["device_id"] == backup_id
        assert sync_usb(old)["type"] == "heartbeat_ack"
        recovered = data(send(client, "POST", transfer, old_android, {
            "device_id": old_id, "expected_generation": offline["generation"],
        }, key="recover-offline"))
        assert recovered["id"] == session_id and recovered["device_id"] == old_id
        assert recovered["status"] == "paused" and recovered["generation"] == offline["generation"] + 1
        assert datetime.fromisoformat(recovered["transfer_ready_at"]) > utc_now()
        assert old.receive_json()["payload"]["status"] == "paused"

        stopping = data(send(client, "POST", controls, old_android, {
            "action": "stop", "expected_generation": recovered["generation"],
        }), 202)
        assert stopping["status"] == "stopping"
        assert old.receive_json()["payload"]["status"] == "stopping"
        old.send_json({"v": 1, "type": "stop_ack", "session_id": session_id, "generation": stopping["generation"]})
        assert sync_usb(old)["type"] == "heartbeat_ack"
        assert data(send(client, "GET", path, old_android))["status"] == "stopping"
        fresh = data(send(client, "POST", "/app/sessions", old_android, {
            "room_id": room_id, "device_id": old_id, "mode": "attended",
        }), 201)
        denied = send(client, "POST", f"/app/sessions/{fresh['id']}/controls", old_android, {
            "action": "start", "expected_generation": fresh["generation"],
        })
        assert denied.status_code == 409
        with sessions.begin() as db:
            reserve_sqlite_writer(db)
            db.get(LiveSession, session_id).transfer_ready_at = utc_now() - timedelta(seconds=1)
        assert data(send(client, "GET", path, old_android))["status"] == "ended"


@pytest.mark.parametrize("controller_loss", ["expired", "revoked"])
def test_fresh_login_can_only_end_paused_transfer_after_controller_loss(transfer_client, controller_loss):
    client = transfer_client
    admin = login(client, "platform-admin", "local-transfer-admin-only", "web")
    owner = data(send(client, "POST", "/admin/users", admin, {
        "username": "transfer-recovery", "workspace_name": "接手后登录联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, owner["username"], owner["initial_password"], "web")
    old = login(client, owner["username"], owner["initial_password"], "android")
    backup = login(client, owner["username"], owner["initial_password"], "android")
    old_id, _ = register(client, old, "原设备")
    installation = {"installation_id": str(uuid4()), "label": "备用设备"}
    backup_id = data(send(client, "POST", "/app/installations", backup, installation), 201)["id"]
    room_id = data(send(client, "POST", "/rooms", web, {"room_key": "demo-room", "label": "测试房间"}), 201)["id"]
    question = "杯子可以折叠吗？"
    draft = send(client, "POST", "/faq", web, {"room_id": room_id, "question": question, "answer": "可以。"})
    faq_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/faq/{faq_id}/publish", web, etag=draft.headers["ETag"]))

    created = data(send(client, "POST", "/app/sessions", old, {
        "room_id": room_id, "device_id": old_id, "mode": "attended",
    }), 201)
    path = f"/app/sessions/{created['id']}"
    controls = path + "/controls"
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        scene = db.get(LiveSession, created["id"])
        for device_id in (old_id, backup_id):
            db.add(DeviceSignal(device_id=device_id, workspace_id=scene.workspace_id, connection_id=str(uuid4()),
                                seen_at=utc_now(), usb_ready=True, route="USB"))
    started = data(send(client, "POST", controls, old, {
        "action": "start", "expected_generation": created["generation"],
    }), 202)
    comment = data(send(client, "POST", path + "/fixture-comments", old, {"text": question}))
    assert comment["task_id"] is not None
    with sessions.begin() as db:
        db.get(DeviceSignal, backup_id).seen_at = utc_now()
    moved = data(send(client, "POST", path + "/device-transfer", backup, {
        "device_id": backup_id, "expected_generation": started["generation"],
    }))
    assert moved["status"] == "paused"
    generation = moved["generation"]
    stop = {"action": "stop", "expected_generation": generation}
    resume = {"action": "resume", "expected_generation": generation}
    for action in (stop, resume):
        denied = send(client, "POST", controls, old, action)
        assert denied.status_code == 409 and denied.json()["error"]["code"] == "session_controller_changed"

    with sessions.begin() as db:
        scene = db.get(LiveSession, created["id"])
        scene.transfer_ready_at = utc_now() + timedelta(hours=1)
        controller_id = scene.controller_session_id
        controller = db.get(AuthSession, controller_id)
        if controller_loss == "revoked":
            controller.revoked_at = utc_now()
        else:
            controller.expires_at = utc_now() - timedelta(seconds=1)
        assert db.get(PlaybackTask, comment["task_id"]).status == "stopped"

    fresh = login(client, owner["username"], owner["initial_password"], "android")
    assert data(send(client, "POST", "/app/installations", fresh, installation))["id"] == backup_id
    current_path = f"/app/sessions/current?device_id={backup_id}"
    restored = data(send(client, "GET", current_path, fresh))
    assert restored["id"] == created["id"] and restored["status"] == "paused"
    rejected_resume = send(client, "POST", controls, fresh, resume)
    assert rejected_resume.status_code == 409
    assert rejected_resume.json()["error"]["code"] == "session_controller_expired"
    early_stop = send(client, "POST", controls, fresh, stop)
    assert early_stop.status_code == 409 and early_stop.json()["error"]["code"] == "device_transfer_wait"

    with sessions.begin() as db:
        db.get(LiveSession, created["id"]).transfer_ready_at = utc_now() - timedelta(seconds=1)
    denied_resume = send(client, "POST", controls, fresh, resume)
    assert denied_resume.status_code == 409 and denied_resume.json()["error"]["code"] == "session_controller_expired"
    stale_stop = send(client, "POST", controls, fresh, {**stop, "expected_generation": generation - 1})
    assert stale_stop.status_code == 409 and stale_stop.json()["error"]["code"] == "generation_conflict"
    assert data(send(client, "GET", current_path, fresh))["status"] == "paused"
    ended = data(send(client, "POST", controls, fresh, stop, key="end-only-recovery"), 202)
    assert ended["id"] == created["id"] and ended["status"] == "ended"
    assert ended["generation"] == generation + 1 and ended["status_reason_code"] == "user_stopped"
    assert data(send(client, "GET", current_path, fresh)) is None
    assert data(send(client, "POST", controls, fresh, stop, key="end-only-recovery"), 202) == ended
    different = send(client, "POST", controls, fresh, {**stop, "expected_generation": generation + 1}, key="end-only-recovery")
    assert different.status_code == 409 and different.json()["error"]["code"] == "idempotency_conflict"
    wrong_replay = send(client, "POST", controls, old, stop, key="end-only-recovery")
    assert wrong_replay.status_code == 409 and wrong_replay.json()["error"]["code"] == "session_controller_changed"
    with sessions.begin() as db:
        scene = db.get(LiveSession, created["id"])
        assert scene.controller_session_id == controller_id and scene.lease_id is None and scene.ended_at is not None
        task = db.get(PlaybackTask, comment["task_id"])
        assert task.generation == started["generation"] and task.status == "stopped"
        db.get(DeviceSignal, backup_id).seen_at = utc_now()

    new_scene = data(send(client, "POST", "/app/sessions", fresh, {
        "room_id": room_id, "device_id": backup_id, "mode": "attended",
    }), 201)
    assert new_scene["id"] != created["id"] and new_scene["status"] == "ready"
    new_started = data(send(client, "POST", f"/app/sessions/{new_scene['id']}/controls", fresh, {
        "action": "start", "expected_generation": new_scene["generation"],
    }), 202)
    assert new_started["status"] == "active"
    assert data(send(client, "GET", path, fresh))["status"] == "ended"


def test_device_transfer_rechecks_original_platform_scene_and_discards_old_source(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client)
    path = f"/app/sessions/{session_id}"
    backup_id, _ = register(client, android, "备用设备")
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        scene = db.get(LiveSession, session_id)
        for device_id in (scene.device_id, backup_id):
            db.add(DeviceSignal(device_id=device_id, workspace_id=scene.workspace_id,
                                connection_id=str(uuid4()), seen_at=utc_now(), usb_ready=True, route="USB"))

    starting = data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    moved = data(send(client, "POST", path + "/device-transfer", android, {
        "device_id": backup_id, "expected_generation": starting["generation"],
    }))
    assert moved["platform_session_id"] == PLATFORM_SESSION_ID
    assert not worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    worker.record_comment(sessions, subscription, candidate("replayed-by-old-source", utc_now()))
    assert data(send(client, "GET", path + "/comments", android))["items"] == []
    with sessions.begin() as db:
        db.get(LiveSession, session_id).transfer_ready_at = utc_now() - timedelta(seconds=1)
        db.get(DeviceSignal, backup_id).seen_at = utc_now()

    resumed = data(send(client, "POST", path + "/controls", android, {
        "action": "resume", "expected_generation": moved["generation"],
    }))
    assert resumed["status"] == "starting"
    replacement = worker.claim_source(sessions)
    assert replacement and replacement.generation == resumed["generation"]
    assert not worker.maintain_source(sessions, replacement, "99999999991")
    ended = data(send(client, "GET", path, android))
    assert ended["status"] == "ended" and ended["platform_session_id"] == PLATFORM_SESSION_ID
    assert ended["playback"]["available"] is False
    with sessions() as db:
        assert db.get(LiveSession, session_id).lease_id is None
