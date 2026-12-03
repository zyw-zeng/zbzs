import asyncio
import hashlib
import io
import json
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from app import runtime, runtime_stream, security, start_readiness, worker
from app.adapters.douyinlive import CommentCandidate, RoomProbe, RoomStatus
from app.adapters.minimax import AudioResult
from app.config import Settings
from app.db import as_utc, reserve_sqlite_writer, utc_now
from app.main import create_app
from app.models import AuthSession, User
from app.provision import main as provision_command
from app.runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackReceipt, PlaybackTask, RuntimeRequest
from test_runtime import PREFIX, data, login, send


ROOM_KEY = "123456789"
PLATFORM_SESSION_ID = "987654321"
QUESTION = "可以折叠吗"
APPROVED_ANSWER = "可以折叠后收纳。"
SECOND_QUESTION = "可以放在哪里？"


def sample_audio():
    audio = io.BytesIO()
    with wave.open(audio, "wb") as output:
        output.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        output.writeframes(b"\x01\x00" * 480)
    return AudioResult(audio.getvalue(), 20)


@pytest.fixture
def real_source_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("ZBZS_DOUYINLIVE_HTTP_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_WS_URL", "ws://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_API_KEY", "test-only-source-key")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_TIMESTAMP_UNIT", "seconds")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_TIMESTAMP_FIELD", "common.createTime")
    settings = Settings(
        dev_mode=True, demo_grants=True, fixture_source=False, demo_room_key=ROOM_KEY,
        database_url="sqlite+pysqlite:///" + (tmp_path / "worker.sqlite3").as_posix(),
        signing_key="local-worker-test-signing-key-only",
        bootstrap_admin_username="platform-admin", bootstrap_admin_password="local-worker-admin-only",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def grant_room(client, owner_id, room_key, *, allow_playback=True, allow_model=False,
               valid_until="2099-12-31", reference="test-grant"):
    """直接通过内部 provision_room 为商户授权直播间（替代已移除的管理端 room-grants 接口）。"""
    from sqlalchemy import select

    from app.models import User
    from app.room_grants import GrantChange, owner_workspace_id, provision_room
    with client.app.state.session_factory.begin() as db:
        workspace_id = owner_workspace_id(db, owner_id)
        actor_id = db.scalar(select(User.id).where(User.role == "platform_admin").limit(1))
        change = GrantChange(room_key, reference, valid_until=valid_until,
                             playback=allow_playback, allow_model=allow_model)
        return provision_room(db, change, workspace_id, actor_id=actor_id, owner_id=owner_id,
                              request_id="test-grant")


def provision(client, *, mode="attended"):
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    account = data(send(client, "POST", "/admin/users", admin, {
        "username": "worker-merchant", "workspace_name": "评论联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, account["username"], account["initial_password"], "web")
    android = login(client, account["username"], account["initial_password"], "android")
    room = data(send(client, "POST", "/rooms", web, {"room_key": ROOM_KEY, "label": "测试房间"}), 201)
    draft = send(client, "POST", "/faq", web, {"room_id": room["id"], "question": QUESTION, "answer": APPROVED_ANSWER})
    faq = data(draft, 201)
    data(send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"]))
    installation = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "测试 Android",
    }), 201)
    device = data(send(client, "POST", f"/app/installations/{installation['id']}/token", android))["device_token"]
    created = data(send(client, "POST", "/app/sessions", android, {
        "room_id": room["id"], "device_id": installation["id"], "mode": mode,
    }), 201)
    return android, device, created["id"]


@pytest.mark.parametrize("release", ["ack", "expiry"])
def test_paused_stop_waits_for_original_device_ack_or_lease_expiry(real_source_client, monkeypatch, release):
    client = real_source_client
    android, original_token, old_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    old_path = f"/app/sessions/{old_id}"
    room_id = data(send(client, "GET", old_path, android))["room_id"]
    spare = data(send(client, "POST", "/app/installations", android,
                      {"installation_id": str(uuid4()), "label": "备用 Android"}), 201)
    spare_token = data(send(client, "POST", f"/app/installations/{spare['id']}/token", android))["device_token"]
    replacement = data(send(client, "POST", "/app/sessions", android,
                             {"room_id": room_id, "device_id": spare["id"], "mode": "attended"}), 201)
    new_path = f"/app/sessions/{replacement['id']}"
    heartbeat = {"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}}

    def connect(token):
        return client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {token}"})

    def control(path, action, generation):
        return send(client, "POST", path + "/controls", android, {"action": action, "expected_generation": generation})

    with connect(original_token) as old_stream, connect(spare_token) as spare_stream:
        for stream in (old_stream, spare_stream):
            stream.send_json({**heartbeat, "type": "hello"})
            assert stream.receive_json()["payload"]["status"] == "idle"
        data(control(old_path, "start", 0), 202)
        assert old_stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = old_stream.receive_json()
        assert active["payload"]["status"] == "active"
        issued_until = datetime.fromisoformat(active["payload"]["server_time"]) + timedelta(
            milliseconds=active["payload"]["remaining_ms"],
        )
        assert issued_until == clock + worker.SOURCE_LEASE
        worker.record_comment(sessions, subscription, candidate("spoken-before-pause", clock))
        task = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, task, state.runtime_media, audio=sample_audio())
        play = old_stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == task.task_id
        media_path = f"/devices/media/{task.task_id}?task_id={task.task_id}"
        assert send(client, "GET", media_path, original_token).status_code == 200

        paused = data(control(old_path, "pause", active["generation"]))
        cancel = old_stream.receive_json()
        assert cancel["type"] == "cancel" and cancel["lease_id"] is None and cancel["payload"]["remaining_ms"] == 0
        assert paused["status"] == "paused" and paused["stop_confirmation"] is None
        assert send(client, "GET", media_path, original_token).status_code == 404
        old_ack = {"v": 1, "type": "stop_ack", "session_id": old_id, "generation": paused["generation"]}
        old_stream.send_json(old_ack)
        old_stream.send_json(heartbeat)
        assert old_stream.receive_json()["type"] == "heartbeat_ack"
        assert data(send(client, "GET", old_path, android))["status"] == "paused"

        stopping = data(control(old_path, "stop", paused["generation"]), 202)
        assert stopping["status"] == "stopping" and stopping["stop_confirmation"] is None
        stop_frame = old_stream.receive_json()
        assert stop_frame["payload"]["status"] == "stopping" and stop_frame["payload"]["remaining_ms"] == 0
        old_stream.send_json(old_ack)
        old_stream.send_json(heartbeat)
        assert old_stream.receive_json()["type"] == "heartbeat_ack"
        blocked = control(new_path, "start", 0)
        assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "live_conflict")

        if release == "ack":
            old_stream.send_json({**old_ack, "generation": stopping["generation"]})
            assert old_stream.receive_json()["payload"]["status"] == "ended"
        else:
            clock = issued_until - timedelta(milliseconds=1)
            assert data(send(client, "GET", old_path, android))["status"] == "stopping"
            clock = issued_until
        ended = data(send(client, "GET", old_path, android))
        assert ended["status"] == "ended" and ended["status_reason_code"] == "user_stopped"
        assert ended["stop_confirmation"] == ("device_ack" if release == "ack" else "lease_expired")
        spare_stream.send_json(heartbeat)
        assert spare_stream.receive_json()["type"] == "heartbeat_ack"
        data(control(new_path, "start", 0), 202)
        assert spare_stream.receive_json()["payload"]["status"] == "starting"
        next_subscription = worker.claim_source(sessions)
        assert next_subscription.session_id == replacement["id"]
        assert worker.maintain_source(sessions, next_subscription, PLATFORM_SESSION_ID)
        assert spare_stream.receive_json()["payload"]["status"] == "active"
        with sessions() as db:
            assert db.get(PlaybackTask, task.task_id).status == "stopped"


@pytest.mark.parametrize("device_login", ["controller", "separate"])
def test_real_source_heartbeat_keeps_controller_deadline_on_wire_and_in_database(real_source_client, monkeypatch, device_login):
    client = real_source_client
    android, device, scene_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    clock = utc_now().replace(microsecond=0)
    cutoff = clock + timedelta(seconds=3)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    monkeypatch.setattr(security, "utc_now", lambda: clock)
    with sessions.begin() as db:
        scene = db.get(LiveSession, scene_id)
        controller_id, device_id = scene.controller_session_id, scene.device_id
        controller = db.get(AuthSession, controller_id)
        controller.expires_at = cutoff
        if device_login == "separate":
            second_login = AuthSession(user_id=controller.user_id, workspace_id=controller.workspace_id,
                                       audience=controller.audience, credential_version=controller.credential_version,
                                       refresh_digest=security.opaque_digest(str(uuid4())), expires_at=clock + timedelta(minutes=5))
            db.add(second_login)
            db.flush()
            other_login_token, _ = security.issue_access(state.settings, db.get(User, second_login.user_id), second_login)
    if device_login == "separate":
        device = data(send(client, "POST", f"/app/installations/{device_id}/token", other_login_token))["device_token"]

    controls = f"/app/sessions/{scene_id}/controls"
    heartbeat = {"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}}
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({**heartbeat, "type": "hello"})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", controls, android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        started = stream.receive_json()
        assert started["payload"]["status"] == "active" and started["payload"]["remaining_ms"] == 3000

        stream.send_json(heartbeat)
        renewed = stream.receive_json()
        assert renewed["type"] == "lease" and renewed["lease_id"] == started["lease_id"]
        assert renewed["payload"]["remaining_ms"] == 3000
        with sessions() as db:
            assert as_utc(db.get(LiveSession, scene_id).lease_expires_at) == cutoff

        if device_login == "separate":
            worker.record_comment(sessions, subscription, candidate("before-controller-expiry", clock))
            task = worker.claim_generation(sessions, "reply")
            worker.finish_generation(sessions, task, state.runtime_media, audio=sample_audio())
            play = stream.receive_json()
            assert play["type"] == "play" and play["task_id"] == task.task_id
            media = f"/devices/media/{task.task_id}?task_id={task.task_id}"
            assert send(client, "GET", media, device).status_code == 200
            # Even a legacy lease with a later deadline cannot authorize this device after its controller expires.
            with sessions.begin() as db:
                clock = cutoff - timedelta(seconds=1)
                db.get(AuthSession, controller_id).expires_at = clock
            stream.send_json(heartbeat)
            cancelled = stream.receive_json()
            assert cancelled["type"] == "cancel" and cancelled["lease_id"] is None
            assert cancelled["payload"]["remaining_ms"] == 0
            assert cancelled["payload"]["status_reason_code"] == "authorization_revoked"
            assert send(client, "GET", media, device).status_code == 404
            with sessions() as db:
                assert db.get(LiveSession, scene_id).status == "paused"


@pytest.mark.parametrize("action", ["start", "stop"])
def test_replayed_control_settles_scene_before_reporting_current_state(real_source_client, monkeypatch, action):
    client = real_source_client
    # Shadow start is independent of a device disconnect; still exercise replay after its source deadline.
    android, device, scene_id = provision(client, mode="shadow" if action == "start" else "attended")
    sessions = client.app.state.session_factory
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    controls = f"/app/sessions/{scene_id}/controls"

    def control(kind, generation, key=None):
        return send(client, "POST", controls, android, {"action": kind, "expected_generation": generation}, key=key)

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        assert data(control("start", 0, "field-start"), 202)["status"] == "starting"
        assert stream.receive_json()["payload"]["status"] == "starting"
        if action == "stop":
            source = worker.claim_source(sessions)
            assert worker.maintain_source(sessions, source, PLATFORM_SESSION_ID)
            assert stream.receive_json()["payload"]["status"] == "active"
            assert data(control("stop", 1, "field-stop"), 202)["status"] == "stopping"
            assert stream.receive_json()["payload"]["status"] == "stopping"
        # Lost HTTP response followed by a device disconnect with no more heartbeats or stop ACK.

    original_status = "starting" if action == "start" else "stopping"
    original_generation = 1 if action == "start" else 2
    with sessions() as db:
        original = db.get(LiveSession, scene_id)
        assert (original.status, original.generation) == (original_status, original_generation)
        clock = as_utc(original.source_expires_at if action == "start" else original.lease_expires_at)

    key, generation = ("field-start", 0) if action == "start" else ("field-stop", 1)
    changed = control(action, generation + 1, key)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "idempotency_conflict"
    result = data(control(action, generation, key), 202)
    expected = ("paused", "source_lease_expired", 2, None) if action == "start" else (
        "ended", "user_stopped", 2, "lease_expired",
    )
    assert (result["status"], result["status_reason_code"], result["generation"], result["stop_confirmation"]) == expected
    assert data(control(action, generation, key), 202) == result
    with sessions() as db:
        assert db.get(LiveSession, scene_id).status == expected[0]
        receipts = db.scalars(select(RuntimeRequest).where(RuntimeRequest.operation == f"session:{scene_id}")).all()
        assert {receipt.key for receipt in receipts} == ({"field-start"} if action == "start" else {"field-start", "field-stop"})
        incidents = db.scalars(select(LiveIncident.code).where(LiveIncident.session_id == scene_id)).all()
        assert incidents == (["source_lease_expired"] if action == "start" else [])


def test_resumed_scene_syncs_new_lease_before_dispatch_on_delayed_socket(real_source_client, monkeypatch):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    for module in (runtime, runtime_stream):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    hold = Event()
    waiting = Event()
    release = Event()
    tick = runtime_stream.tick

    def hold_tick(*args, **kwargs):
        if hold.is_set():
            waiting.set()
            assert release.wait(10)
        return tick(*args, **kwargs)

    monkeypatch.setattr(runtime_stream, "tick", hold_tick)
    path = f"/app/sessions/{session_id}/controls"

    def control(action, generation, response_code=200):
        return data(send(client, "POST", path, android, {"action": action, "expected_generation": generation}), response_code)

    def prepare(subscription, message_id):
        worker.record_comment(sessions, subscription, candidate(message_id, clock))
        generation = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, generation, state.runtime_media, audio=sample_audio())
        return generation.task_id

    def media(task):
        return f"/devices/media/{task}?task_id={task}"

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        control("start", 0, 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        old = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, old, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        old_task = prepare(old, "before-delayed-resume")
        old_play = stream.receive_json()
        assert old_play["type"] == "play" and old_play["task_id"] == old_task
        assert send(client, "GET", media(old_task), device).status_code == 200

        hold.set()
        try:
            assert waiting.wait(4)
            paused = control("pause", old.generation)
            resumed = control("resume", paused["generation"])
            assert resumed["status"] == "starting"
            new = worker.claim_source(sessions)
            assert new.generation == resumed["generation"] and worker.maintain_source(sessions, new, PLATFORM_SESSION_ID)
            new_task = prepare(new, "after-delayed-resume")
            assert send(client, "GET", media(old_task), device).status_code == 404
        finally:
            release.set()

        sync = stream.receive_json()
        assert sync["type"] == "sync", sync
        assert sync["payload"]["status"] == "active" and sync["payload"]["remaining_ms"] > 0
        assert sync["lease_id"] and sync["lease_id"] != old_play["lease_id"] and sync["generation"] == new.generation
        assert sync["payload"]["last_seq"] == old_play["seq"]
        play = stream.receive_json()
        assert (play["type"], play["task_id"], play["generation"], play["lease_id"], play["seq"]) == (
            "play", new_task, new.generation, sync["lease_id"], old_play["seq"] + 1,
        )
        assert send(client, "GET", media(new_task), device).status_code == 200
        with sessions() as db:
            assert db.get(PlaybackTask, old_task).status == "stopped"
            assert db.get(PlaybackTask, new_task).status == "dispatched"


def test_media_requires_fresh_device_route_before_the_socket_can_cancel(real_source_client, monkeypatch):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    hold_tick = Event()
    tick_waiting = Event()
    release_tick = Event()
    tick = runtime_stream.tick

    def delay_socket_tick(*args, **kwargs):
        if hold_tick.is_set():
            tick_waiting.set()
            assert release_tick.wait(10)
        return tick(*args, **kwargs)

    monkeypatch.setattr(runtime_stream, "tick", delay_socket_tick)
    path = f"/app/sessions/{session_id}"
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        source = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, source, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, source, candidate("fresh-route-required", clock))
        generation = worker.claim_generation(sessions)
        worker.finish_generation(sessions, generation, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == generation.task_id
        media = f"/devices/media/{generation.task_id}?task_id={generation.task_id}"

        hold_tick.set()
        try:
            assert tick_waiting.wait(5)
            clock += runtime.SIGNAL_TIMEOUT - timedelta(milliseconds=1)
            assert send(client, "GET", media, device).status_code == 200
            clock += timedelta(milliseconds=1)
            scene = data(send(client, "GET", path, android))
            assert scene["status"] == "active" and not scene["playback"]["available"]
            denied = send(client, "GET", media, device)
            assert denied.status_code == 404
            assert denied.json()["error"]["code"] == "media_not_available"
            with sessions() as db:
                assert db.get(PlaybackTask, generation.task_id).status == "dispatched"
        finally:
            release_tick.set()

        cancel = stream.receive_json()
        assert cancel["type"] == "cancel" and cancel["payload"]["status_reason_code"] == "device_heartbeat_timeout"


def test_device_media_serves_only_bytes_bound_to_the_dispatched_task(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", f"/app/sessions/{session_id}/controls", android,
                  {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        source = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, source, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"

        worker.record_comment(sessions, source, candidate("confirm-private-media-content", utc_now()))
        generation = worker.claim_generation(sessions)
        audio = sample_audio()
        worker.finish_generation(sessions, generation, state.runtime_media, audio=audio)
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == generation.task_id
        media = f"/devices/media/{generation.task_id}?task_id={generation.task_id}"
        path = state.runtime_media / f"{generation.task_id}.wav"
        valid = send(client, "GET", media, device)
        assert valid.status_code == 200 and valid.content == audio.wav
        assert valid.headers["Cache-Control"] == "private, no-store"
        assert int(valid.headers["Content-Length"]) == play["payload"]["size_bytes"]
        assert hashlib.sha256(valid.content).hexdigest() == play["payload"]["sha256"]

        wrong_last_byte = bytes([audio.wav[-1] ^ 1])
        for replacement in (audio.wav[:-1] + wrong_last_byte, audio.wav[:-1], audio.wav + b"x"):
            path.write_bytes(replacement)
            unavailable = send(client, "GET", media, device)
            assert unavailable.status_code == 404
            assert unavailable.json()["error"]["code"] == "media_not_available"

        path.write_bytes(audio.wav)
        restored = send(client, "GET", media, device)
        assert restored.status_code == 200 and restored.content == audio.wav


def test_socket_keeps_usb_state_when_optional_hardware_label_cannot_be_stored(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    sessions = client.app.state.session_factory
    path = f"/app/sessions/{session_id}"
    device_id = data(send(client, "GET", path, android))["device_id"]

    def route(stream, kind, ready, label):
        stream.send_text(json.dumps({"v": 1, "type": kind, "payload": {"usb_ready": ready, "route": label}}))

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        route(stream, "hello", True, "声卡\0接口")
        assert stream.receive_json()["payload"]["status"] == "idle"
        with sessions() as db:
            signal = db.get(DeviceSignal, device_id)
            assert signal.usb_ready and signal.route is None

        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        source = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, source, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"

        route(stream, "heartbeat", True, "USB 声卡" * 30)
        assert stream.receive_json()["type"] == "lease"
        with sessions() as db:
            signal = db.get(DeviceSignal, device_id)
            assert signal.usb_ready and signal.route == ("USB 声卡" * 30)[:100]

        route(stream, "route_status", False, "声卡\ud800接口")
        cancel = stream.receive_json()
        assert cancel["type"] == "cancel" and cancel["payload"]["status_reason_code"] == "usb_unavailable"
        with sessions() as db:
            signal = db.get(DeviceSignal, device_id)
            assert not signal.usb_ready and signal.route is None


def test_source_activation_requires_same_current_usb_heartbeat_as_start_check(real_source_client, monkeypatch):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{session_id}"
    draft = data(send(client, "GET", path, android))
    device_id = draft["device_id"]
    readiness = f"/app/rooms/{draft['room_id']}/start-readiness?mode=attended&device_id={device_id}"
    clock = utc_now()
    reported_at = clock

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

    def wait_for_source(*args, **kwargs):
        if hold.is_set():
            waiting.set()
            assert release.wait(10)
        return tick(*args, **kwargs)

    monkeypatch.setattr(runtime_stream, "tick", wait_for_source)
    heartbeat = {"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}}
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({**heartbeat, "type": "hello"})
        assert stream.receive_json()["payload"]["status"] == "idle"
        assert data(send(client, "GET", readiness, android))["checks"]["device"] == "usb_ready"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"

        hold.set()
        try:
            assert waiting.wait(4)
            clock = reported_at - timedelta(seconds=1)
            assert data(send(client, "GET", readiness, android))["checks"]["device"] == "offline"
            subscription = worker.claim_source(sessions)
            assert subscription and not worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
            with sessions() as db:
                signal = db.get(DeviceSignal, device_id)
                row = db.get(LiveSession, session_id)
                assert signal.usb_ready and as_utc(signal.seen_at) == reported_at
                assert (row.status, row.status_reason_code, row.lease_id) == ("paused", "device_route_unavailable", None)
        finally:
            release.set()
        paused = stream.receive_json()
        assert paused["payload"]["status_reason_code"] == "device_route_unavailable"
        stream.send_json(heartbeat)
        assert stream.receive_json()["type"] == "heartbeat_ack"
        assert data(send(client, "GET", readiness, android))["checks"]["device"] == "usb_ready"

        data(send(client, "POST", path + "/controls", android, {"action": "resume", "expected_generation": paused["generation"]}))
        assert stream.receive_json()["payload"]["status"] == "starting"
        recovered = worker.claim_source(sessions)
        assert recovered and worker.maintain_source(sessions, recovered, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        comment = CommentCandidate(QUESTION, "fresh-after-clock-change", clock, clock, PLATFORM_SESSION_ID, True)
        worker.record_comment(sessions, recovered, comment)
        current = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, current, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == current.task_id and play["generation"] == recovered.generation


@pytest.mark.parametrize("ending", ["disconnect", "replacement"])
def test_device_reconnect_during_source_confirmation_requires_manual_resume(real_source_client, monkeypatch, ending):
    client = real_source_client
    android, device, scene_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{scene_id}"
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    closed = Event()
    close_connection = runtime_stream.close_connection

    def observe_close(*args):
        close_connection(*args)
        closed.set()

    monkeypatch.setattr(runtime_stream, "close_connection", observe_close)

    def connect(stack):
        stream = stack.enter_context(client.websocket_connect(
            PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"},
        ))
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        return stream, stream.receive_json()

    def control(action, generation, key=None):
        return send(client, "POST", path + "/controls", android, {"action": action, "expected_generation": generation}, key=key)

    with ExitStack() as stack:
        original, idle = connect(stack)
        assert idle["payload"]["status"] == "idle"
        data(control("start", 0, "start-before-reconnect"), 202)
        starting = original.receive_json()
        assert starting["payload"]["status"] == "starting"
        old_source = worker.claim_source(sessions)
        assert old_source.generation == starting["generation"]
        assert worker.maintain_source(sessions, old_source)  # HTTP and socket confirmation are still pending.

        if ending == "disconnect":
            original.close()
            assert closed.wait(5)
        current, reconnected = connect(stack)
        assert not worker.maintain_source(sessions, old_source, PLATFORM_SESSION_ID)
        reason = "device_disconnected" if ending == "disconnect" else "device_reconnected"
        assert reconnected["payload"]["status"] == "paused"
        assert reconnected["payload"]["status_reason_code"] == reason
        assert reconnected["generation"] == starting["generation"] + 1 and reconnected["lease_id"] is None
        assert data(send(client, "GET", path, android))["status"] == "paused"
        replayed = data(control("start", 0, "start-before-reconnect"), 202)
        assert (replayed["status"], replayed["generation"]) == ("paused", reconnected["generation"])

        for usb_ready in (False, True):
            current.send_json({"v": 1, "type": "route_status", "payload": {"usb_ready": usb_ready}})
            assert current.receive_json()["type"] == "heartbeat_ack"
            if not usb_ready:
                blocked = control("resume", reconnected["generation"])
                assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "device_route_unavailable")
        data(control("resume", reconnected["generation"]))
        assert current.receive_json()["payload"]["status"] == "starting"
        new_source = worker.claim_source(sessions)
        assert new_source.generation == reconnected["generation"] + 1
        assert worker.maintain_source(sessions, new_source, PLATFORM_SESSION_ID)
        assert current.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, old_source, candidate("old-generation-comment", clock))
        assert worker.claim_generation(sessions, "reply") is None
        worker.record_comment(sessions, new_source, candidate("new-generation-comment", clock))
        current_task = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, current_task, state.runtime_media, audio=sample_audio())
        play = current.receive_json()
        assert play["type"] == "play" and play["task_id"] == current_task.task_id
        assert play["generation"] == new_source.generation


def candidate(message_id, source_at, text=QUESTION):
    # Assert the worker validates the timestamp even if the adapter reports freshness.
    return CommentCandidate(text, message_id, source_at, utc_now(), PLATFORM_SESSION_ID, True)


def with_competing_sqlite_writer(client, operation, *, before_release=None):
    engine = client.app.state.engine
    sessions = client.app.state.session_factory
    ready_to_release = Event()

    def note_writer_attempt(_connection, _cursor, statement, *_):
        if statement == "BEGIN IMMEDIATE":
            ready_to_release.set()

    def attempt():
        try:
            return operation()
        finally:
            ready_to_release.set()

    event.listen(engine, "before_cursor_execute", note_writer_attempt)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with sessions.begin() as device_transaction:
                reserve_sqlite_writer(device_transaction)
                ready_to_release.clear()
                # Hold the device writer until the worker requests the next writer slot or fails.
                job = executor.submit(attempt)
                assert ready_to_release.wait(5)
                if before_release is not None:
                    before_release()
            return job.result(timeout=5)
    finally:
        event.remove(engine, "before_cursor_execute", note_writer_attempt)


def test_sqlite_comment_waits_for_competing_writer(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    data(send(client, "POST", f"/app/sessions/{session_id}/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    with_competing_sqlite_writer(client, lambda: worker.record_comment(sessions, subscription, candidate("concurrent", utc_now())))

    with sessions() as db:
        comment = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id)).one()
        assert (comment.source_message_id, comment.reason_code) == ("concurrent", "shadow_mode")


@pytest.mark.parametrize("by_device", [False, True], ids=["scene-id", "current-device"])
def test_sqlite_android_scene_recovery_waits_before_expiring_source(real_source_client, monkeypatch, by_device):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    scene_path = f"/app/sessions/{session_id}"
    data(send(client, "POST", scene_path + "/controls", android,
              {"action": "start", "expected_generation": 0}), 202)
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)

    with sessions() as db:
        original = db.get(LiveSession, session_id)
        assert original.status == "active"
        deadline = as_utc(original.source_expires_at)
        old_generation = original.generation
        current_path = f"/app/sessions/current?device_id={original.device_id}"

    class ExpiredDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(deadline.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", ExpiredDateTime)
    path = current_path if by_device else scene_path
    response = with_competing_sqlite_writer(client, lambda: send(client, "GET", path, android))
    recovered = data(response)
    assert (recovered["id"], recovered["status"], recovered["status_reason_code"], recovered["generation"]) == (
        session_id, "paused", "source_lease_expired", old_generation + 1,
    )
    assert data(send(client, "GET", current_path if not by_device else scene_path, android)) == recovered
    with sessions() as db:
        recovered_row = db.get(LiveSession, session_id)
        assert recovered_row.status == "paused" and recovered_row.source_owner is None
        incidents = db.scalars(select(LiveIncident).where(LiveIncident.session_id == session_id)).all()
        assert [item.code for item in incidents] == ["source_lease_expired"]


@pytest.mark.parametrize("blocked_at", ["scene_lock", "playback_ack", "queue_update"])
def test_device_tick_does_not_use_a_source_lease_that_expired_while_waiting(real_source_client, monkeypatch, blocked_at):
    client = real_source_client
    _, token, scene_id = provision(client)
    sessions = client.app.state.session_factory
    engine = client.app.state.engine
    heartbeat_at = utc_now()
    previous_signal_at = heartbeat_at - timedelta(seconds=1)
    source_deadline = heartbeat_at + timedelta(seconds=1)
    decision_at = heartbeat_at
    connection = "scene-lock-device"
    lease = "scene-lock-lease"

    with sessions.begin() as db:
        scene = db.get(LiveSession, scene_id)
        scene.status, scene.generation = "active", 1
        scene.source_owner, scene.platform_session_id = "scene-lock-source", PLATFORM_SESSION_ID
        scene.lease_id = lease
        scene.source_expires_at = scene.lease_expires_at = source_deadline
        device_id = scene.device_id
        db.add(DeviceSignal(device_id=device_id, workspace_id=scene.workspace_id, connection_id=connection,
                            usb_ready=True, seen_at=previous_signal_at))
    subscription = worker.Subscription(scene_id, 1, "scene-lock-source", ROOM_KEY)
    monkeypatch.setattr(worker, "utc_now", lambda: heartbeat_at)
    worker.record_comment(sessions, subscription, candidate("scene-lock-ready-reply", heartbeat_at))
    with sessions.begin() as db:
        task = db.scalars(select(PlaybackTask).where(PlaybackTask.session_id == scene_id)).one()
        task.status = "accepted" if blocked_at == "playback_ack" else "ready"
        task.duration_ms = 350
        task_id = task.id

    class Clock(datetime):
        @classmethod
        def now(cls, _timezone=None):
            return decision_at

    def advance_clock_after_lock(_conn, _cursor, statement, _params, _context, _executemany):
        nonlocal decision_at
        sql = statement.lower()
        if ((blocked_at == "scene_lock" and "from live_sessions" in sql)
                or (blocked_at == "playback_ack" and "where playback_tasks.id =" in sql)
                or (blocked_at == "queue_update" and sql.startswith("update playback_tasks"))):
            decision_at = source_deadline + timedelta(seconds=1)

    incoming = {"type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}}
    if blocked_at == "playback_ack":
        incoming = {"type": "playback_ack", "session_id": scene_id, "task_id": task_id, "generation": 1,
                    "lease_id": lease, "event_id": str(uuid4()), "ack_seq": 1, "payload": {"status": "playing"}}
    monkeypatch.setattr(runtime_stream, "datetime", Clock)
    event.listen(engine, "after_cursor_execute", advance_clock_after_lock)
    try:
        messages, marker = runtime_stream.tick(client.app, token, connection, incoming, (scene_id, 1, "active", lease))
    finally:
        event.remove(engine, "after_cursor_execute", advance_clock_after_lock)

    assert [message["type"] for message in messages] == ["cancel"]
    assert messages[0]["payload"]["remaining_ms"] == 0
    assert messages[0]["payload"]["status_reason_code"] == "source_lease_expired"
    assert marker == (scene_id, 2, "paused", None)
    with sessions() as db:
        assert db.get(PlaybackTask, task_id).status == "stopped"
        assert db.scalar(select(PlaybackReceipt.event_id)) is None
        assert as_utc(db.get(DeviceSignal, device_id).seen_at) == (
            previous_signal_at if blocked_at == "playback_ack" else heartbeat_at
        )


@pytest.mark.parametrize("operation", ["claim", "maintain", "disconnect", "lease_expires"])
def test_sqlite_source_writers_wait_and_recheck_the_lease(real_source_client, monkeypatch, operation):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    data(send(client, "POST", f"/app/sessions/{session_id}/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    sessions = client.app.state.session_factory
    clock = utc_now()
    monkeypatch.setattr(worker, "utc_now", lambda: clock)

    if operation == "claim":
        claimed = with_competing_sqlite_writer(client, lambda: worker.claim_source(sessions))
        assert claimed and claimed.session_id == session_id
        with sessions() as db:
            assert db.get(LiveSession, session_id).source_owner == claimed.owner
        return

    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    clock += timedelta(seconds=1)

    def pass_deadline():
        nonlocal clock
        clock += worker.SOURCE_LEASE

    if operation == "disconnect":
        with_competing_sqlite_writer(client, lambda: worker.source_failure(sessions, subscription, "source_disconnected"))
    else:
        maintained = with_competing_sqlite_writer(
            client, lambda: worker.maintain_source(sessions, subscription),
            before_release=pass_deadline if operation == "lease_expires" else None,
        )
        assert maintained is (operation == "maintain")
    with sessions() as db:
        scene = db.get(LiveSession, session_id)
        fault = db.scalar(select(LiveIncident).where(LiveIncident.session_id == session_id))
        if operation == "maintain":
            assert scene.status == "active" and as_utc(scene.source_expires_at) == clock + worker.SOURCE_LEASE
            assert fault is None
        else:
            reason = "source_disconnected" if operation == "disconnect" else "source_lease_expired"
            assert scene.status == "paused" and scene.source_owner is None and scene.source_expires_at is None
            assert scene.status_reason_code == fault.code == reason
            assert as_utc(fault.occurred_at) == clock


@pytest.mark.parametrize("ending", ["stop", "usb_loss", "platform_rollover"])
def test_real_source_worker_gates_and_cancels_playback(real_source_client, ending):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{session_id}"
    revokes_room = ending in {"authorization_revoke", "web_revoke"}
    stops_for_authorization = revokes_room or ending == "web_downgrade"
    audio = sample_audio()
    room_id = data(send(client, "GET", path, android))["room_id"]
    extra = send(client, "POST", "/faq", android, {"room_id": room_id, "question": SECOND_QUESTION, "answer": "请平放。"})
    extra_id = data(extra, 201)["id"]
    data(send(client, "POST", f"/faq/{extra_id}/publish", android, etag=extra.headers["ETag"]))

    with ExitStack() as sockets:
        stream = sockets.enter_context(client.websocket_connect(PREFIX + "/devices/stream",
                                                                  headers={"Authorization": f"Bearer {device}"}))
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        if ending == "platform_rollover":
            install = data(send(client, "POST", "/app/installations", android,
                                {"installation_id": str(uuid4()), "label": "备用 Android"}), 201)
            alternate = data(send(client, "POST", f"/app/installations/{install['id']}/token", android))["device_token"]
            spare = sockets.enter_context(client.websocket_connect(PREFIX + "/devices/stream",
                                                                     headers={"Authorization": f"Bearer {alternate}"}))
            spare.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
            assert spare.receive_json()["payload"]["status"] == "idle"
            original_installation = data(send(client, "GET", path, android))["device_id"]
            ready = [data(send(client, "POST", "/app/sessions", android,
                               {"room_id": room_id, "device_id": instance, "mode": "attended"}), 201)
                     for instance in (original_installation, install["id"])]
        starting = data(send(client, "POST", path + "/controls", android, {
            "action": "start", "expected_generation": 0,
        }), 202)
        assert starting["source"] == "douyinlive"
        assert starting["status"] == "starting"
        assert stream.receive_json()["payload"]["status"] == "starting"

        subscription = worker.claim_source(sessions)
        assert subscription is not None and subscription.live_id == ROOM_KEY
        assert worker.claim_source(sessions) is None
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = stream.receive_json()
        assert active["type"] == "sync"
        assert active["payload"]["status"] == "active" and active["lease_id"]

        worker.record_comment(sessions, subscription, candidate("missing-time", None))
        worker.record_comment(sessions, subscription, candidate("stale", utc_now() - timedelta(seconds=30)))
        fresh = candidate("fresh", utc_now() - timedelta(seconds=6))
        worker.record_comment(sessions, subscription, fresh)
        worker.record_comment(sessions, subscription, fresh)
        with sessions() as db:
            comments = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id)).all()
            assert {event.source_message_id: event.decision for event in comments} == {
                "missing-time": "shadow", "stale": "shadow", "fresh": "queued",
            }
            assert len(comments) == 3
            task = db.scalars(select(PlaybackTask).where(PlaybackTask.session_id == session_id)).one()
            assert task.status == "queued"
            assert as_utc(task.expires_at) == fresh.received_at + timedelta(seconds=12)
            task_id = task.id

        generation = worker.claim_generation(sessions)
        assert generation.task_id == task_id
        assert generation.text == APPROVED_ANSWER
        assert generation.provider_voice_id == "female-shaonv"
        worker.finish_generation(sessions, generation, state.runtime_media, audio=audio)
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == task_id
        assert play["payload"]["sha256"] == hashlib.sha256(audio.wav).hexdigest()
        assert play["payload"]["duration_ms"] == audio.duration_ms
        media_path = f"/devices/media/{task_id}?task_id={task_id}"
        downloaded = send(client, "GET", media_path, device)
        assert downloaded.status_code == 200 and downloaded.content == audio.wav
        with sessions() as db:
            delivered = db.get(PlaybackTask, task_id)
            assert delivered.created_at <= delivered.generation_started_at <= delivered.audio_ready_at <= delivered.dispatched_at

        if ending == "platform_rollover" or stops_for_authorization:
            identity = {key: play[key] for key in ("session_id", "task_id", "generation", "lease_id")}
            for sequence, status in enumerate(("accepted", "playing"), 1):
                stream.send_json({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                                  "ack_seq": sequence, "payload": {"status": status}})
            stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
            assert stream.receive_json()["type"] == "lease"
            with sessions() as db:
                assert db.get(PlaybackTask, task_id).status == "playing"

        worker.record_comment(sessions, subscription, candidate("second", utc_now(), SECOND_QUESTION))
        late = worker.claim_generation(sessions)
        assert late is not None and late.task_id != task_id
        if ending == "stop":
            stopped = data(send(client, "POST", path + "/controls", android, {
                "action": "stop", "expected_generation": play["generation"],
            }), 202)
            assert stopped["status"] == "stopping"
            expected = "stopping"
        elif ending == "usb_loss":
            stream.send_json({"v": 1, "type": "route_status", "payload": {"usb_ready": False}})
            expected = "paused"
        elif ending == "platform_rollover":
            assert not worker.maintain_source(sessions, subscription, "987654322")
            expected = "stopping"
        elif ending == "authorization_revoke":
            assert provision_command([
                "room-revoke", "--actor", "platform-admin", "--workspace", "worker-merchant",
                "--room-key", ROOM_KEY, "--authorization-ref", "REVOKE-TEST",
            ], settings=state.settings) == 0
            expected = "stopping"
        else:
            admin = login(client, "platform-admin", "local-worker-admin-only", "web")
            owner, = data(send(client, "GET", "/admin/users?q=worker-merchant", admin))["items"]
            grants_path = f"/admin/users/{owner['id']}/room-grants"
            grant, = data(send(client, "GET", grants_path, admin))["items"]
            grant_path = f"{grants_path}/{grant['id']}"
            if ending == "web_revoke":
                saved = data(send(client, "POST", grant_path + "/revoke", admin,
                                  {"authorization_ref": "WEB-REVOKE-TEST"}, etag=grant["etag"]))
                assert saved["status"] == "revoked"
            else:
                saved = data(send(client, "PATCH", grant_path, admin, {"authorization_ref": "WEB-DOWNGRADE-TEST",
                                  "valid_until": "2099-12-31", "allow_playback": False}, etag=grant["etag"]))
                assert saved["status"] == "active" and not saved["allow_playback"]
            expected = "stopping"
        cancel = stream.receive_json()
        assert cancel["type"] == "cancel"
        assert cancel["payload"]["status"] == expected
        assert cancel["lease_id"] is None
        reason = {
            "stop": "user_stopped", "usb_loss": "usb_unavailable", "platform_rollover": "platform_session_changed",
            "authorization_revoke": "authorization_revoked", "web_revoke": "authorization_revoked",
            "web_downgrade": "authorization_revoked",
        }[ending]
        scene = data(send(client, "GET", path, android))
        assert scene["status_reason_code"] == reason
        assert cancel["session_id"] == session_id and cancel["generation"] > play["generation"]
        assert cancel["payload"]["status_reason_code"] == reason
        if ending == "platform_rollover":
            assert scene["status"] == "stopping" and scene["platform_session_id"] == PLATFORM_SESSION_ID
            assert scene["stop_confirmation"] is None and cancel["payload"]["remaining_ms"] == 0
            for draft in ready:
                blocked = send(client, "POST", f"/app/sessions/{draft['id']}/controls", android,
                               {"action": "start", "expected_generation": 0})
                assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "live_conflict")
        assert send(client, "GET", media_path, device).status_code == 404

        assert not worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        worker.finish_generation(sessions, late, state.runtime_media, audio=audio)
        with sessions() as db:
            assert db.get(PlaybackTask, task_id).status == "stopped"
            assert db.get(PlaybackTask, late.task_id).status == "stopped"
            if stops_for_authorization:
                live = db.get(LiveSession, session_id)
                assert live.source_owner is None and live.source_expires_at is None
                incident = db.scalar(select(LiveIncident).where(LiveIncident.session_id == session_id,
                                                                 LiveIncident.code == "authorization_revoked"))
                assert incident is not None
        assert not (state.runtime_media / f"{late.task_id}.wav").exists()

        if ending in {"stop", "platform_rollover"} or stops_for_authorization:
            stream.send_json({"v": 1, "type": "stop_ack", "session_id": session_id, "generation": cancel["generation"]})
            assert stream.receive_json()["payload"]["status"] == "ended"
            ended = data(send(client, "GET", path, android))
            assert ended["stop_confirmation"] == "device_ack"
            assert ended["status_reason_code"] == reason
            if ending == "platform_rollover":
                alternate_path = f"/app/sessions/{ready[1]['id']}/controls"
                spare.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
                assert spare.receive_json()["type"] == "heartbeat_ack"
                data(send(client, "POST", alternate_path, android, {"action": "start", "expected_generation": 0}), 202)
                assert spare.receive_json()["payload"]["status"] == "starting"
                replacement = worker.claim_source(sessions)
                assert replacement.session_id == ready[1]["id"]
                assert worker.maintain_source(sessions, replacement, "987654322")
                assert spare.receive_json()["payload"]["status"] == "active"
            if stops_for_authorization:
                shadow = send(client, "POST", "/app/sessions", android, {
                    "room_id": ended["room_id"], "device_id": ended["device_id"], "mode": "shadow",
                })
                assert shadow.status_code == (403 if revokes_room else 201), shadow.text


def test_source_reader_processes_online_comment_then_offline(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    path = f"/app/sessions/{session_id}"
    starting = data(send(client, "POST", path + "/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    assert starting["status"] == "starting" and starting["source"] == "douyinlive"
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription is not None
    stream_closed = False

    async def probe(live_id):
        assert live_id == ROOM_KEY
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(live_id, *, confirmed_platform_session_id, freshness_since):
        nonlocal stream_closed
        assert live_id == ROOM_KEY and confirmed_platform_session_id == PLATFORM_SESSION_ID
        assert freshness_since <= utc_now()
        try:
            yield RoomStatus("ROOM_ONLINE", "online", ROOM_KEY, utc_now())
            yield candidate("reader-comment", utc_now())
            yield RoomStatus("ROOM_OFFLINE", "offline", ROOM_KEY, utc_now())
            pytest.fail("Reader continued after the offline event")
        finally:
            stream_closed = True

    adapter = SimpleNamespace(probe=probe, events=events)

    async def read():
        await asyncio.wait_for(worker.read_source(sessions, adapter, subscription), timeout=3)

    asyncio.run(read())
    assert stream_closed
    paused = data(send(client, "GET", path, android))
    assert paused["status_reason_code"] == "source_offline"
    comments = data(send(client, "GET", path + "/comments?limit=10", android))["items"]
    assert len(comments) == 1
    assert comments[0]["text"] == QUESTION and comments[0]["decision"] == "shadow"
    assert comments[0]["received_at"].endswith("+00:00")
    with sessions() as db:
        row = db.get(LiveSession, session_id)
        assert row.platform_session_id == PLATFORM_SESSION_ID and row.started_at is not None
        assert row.status == "paused" and row.source_owner is None and row.lease_id is None
        event = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id)).one()
        assert (event.source_message_id, event.text, event.decision) == ("reader-comment", QUESTION, "shadow")
        incident = db.scalars(select(LiveIncident).where(LiveIncident.session_id == session_id)).one()
        assert incident.code == "source_offline"
        assert db.scalar(select(PlaybackTask).where(PlaybackTask.session_id == session_id)) is None


def test_session_recovery_reason_follows_the_current_state(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    sessions = client.app.state.session_factory
    path = f"/app/sessions/{session_id}"
    starting = data(send(client, "POST", path + "/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    current_path = f"/app/sessions/current?device_id={starting['device_id']}"
    assert starting["status_reason_code"] is None
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    with sessions.begin() as db:
        db.add(LiveIncident(id=str(uuid4()), session_id=session_id, code="source_unavailable", occurred_at=utc_now()))

    note = "private note from the operator"
    response = send(client, "POST", path + "/controls", android, {
        "action": "pause", "expected_generation": starting["generation"], "reason": note,
    })
    paused = data(response)
    assert (paused["status"], paused["status_reason_code"]) == ("paused", "user_paused")
    assert note not in response.text
    assert data(send(client, "GET", current_path, android))["status_reason_code"] == "user_paused"
    snapshot, = data(send(client, "GET", "/admin/operations", admin))["sessions"]
    assert snapshot["status_reason_code"] == "user_paused" and snapshot["last_fault_code"] == "source_unavailable"
    for token, prefix in ((android, "/reports"), (admin, "/admin/analytics")):
        detail = data(send(client, "GET", f"{prefix}/sessions/{session_id}", token))
        assert detail["status_reason_code"] == "user_paused"
        assert [item["code"] for item in detail["incidents"]] == ["source_unavailable"]

    resumed = data(send(client, "POST", path + "/controls", android, {
        "action": "resume", "expected_generation": paused["generation"],
    }))
    assert (resumed["status"], resumed["status_reason_code"]) == ("starting", None)
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    assert data(send(client, "GET", current_path, android))["status_reason_code"] is None
    takeover = data(send(client, "POST", path + "/controls", android, {
        "action": "takeover", "expected_generation": resumed["generation"],
    }))
    assert (takeover["status"], takeover["status_reason_code"]) == ("paused", "manual_takeover")

    for legacy_value in (None, "https://private.example/debug"):
        with sessions.begin() as db:
            db.get(LiveSession, session_id).status_reason_code = legacy_value
        response = send(client, "GET", current_path, android)
        assert data(response)["status_reason_code"] is None
        assert "private.example" not in response.text


@pytest.mark.xfail(reason="每商品一条 fact，旧「同商品多主题」场景待改写")
def test_product_fact_decisions_and_withdrawal(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client)
    sessions = client.app.state.session_factory
    path = f"/app/sessions/{session_id}"
    with sessions.begin() as db:
        live = db.get(LiveSession, session_id)
        room_id = live.room_id
        db.add(DeviceSignal(device_id=live.device_id, workspace_id=live.workspace_id,
                            connection_id=str(uuid4()), seen_at=utc_now(), usb_ready=True))

    expiry = utc_now() + timedelta(hours=1)
    product = {"room_id": room_id, "product": "轻行椅",
               "fact": "轻行椅含独立收纳袋。", "expires_at": expiry.isoformat()}
    draft = send(client, "POST", "/products", android, product)
    fact = data(draft, 201)
    publish = send(client, "POST", f"/products/{fact['id']}/publish", android, etag=draft.headers["ETag"])
    published = data(publish)
    revision = published["published_revision"]
    data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    worker.record_comment(sessions, subscription, candidate("product-only", utc_now(), "轻行椅怎么样"))
    worker.record_comment(sessions, subscription, candidate("no-product", utc_now(), "说下包装"))
    worker.record_comment(sessions, subscription, candidate("product-fact", utc_now(), "轻行椅的包装是什么？"))
    job = worker.claim_generation(sessions)
    assert job is not None and job.text == product["fact"]

    extra = send(client, "POST", "/products", android, {**product, "fact": "使用纸箱。"})
    extra_id = data(extra, 201)["id"]
    data(send(client, "POST", f"/products/{extra_id}/publish", android, etag=extra.headers["ETag"]))
    worker.record_comment(sessions, subscription, candidate("ambiguous", utc_now(), "轻行椅有哪些包装"))
    detail = data(send(client, "GET", f"/reports/sessions/{session_id}", android))
    decisions = {item["text"]: item for item in detail["comment_decisions"]}
    assert decisions["说下包装"]["reason_code"] == "no_match"
    assert decisions["轻行椅有哪些包装"]["reason_code"] == "ambiguous_fact"
    matched = decisions["轻行椅的包装是什么？"]
    assert matched["action"] == "speak" and matched["reason_code"] == "product_fact_match"
    assert matched["evidence"] == {"type": "product_fact", "id": fact["id"], "revision": revision,
                                  "product": "轻行椅", "published_at": published["published_at"]}

    withdrawal = send(client, "POST", f"/products/{fact['id']}/withdraw", android, etag=publish.headers["ETag"])
    data(withdrawal)
    republication = data(send(client, "POST", f"/products/{fact['id']}/publish", android,
                              etag=withdrawal.headers["ETag"]))
    assert republication["published_revision"] == revision
    worker.finish_generation(sessions, job, client.app.state.runtime_media, audio=sample_audio())
    with sessions() as db:
        assert db.get(PlaybackTask, job.task_id).status == "stopped"
    assert not (client.app.state.runtime_media / f"{job.task_id}.wav").exists()

    from app.reply_decisions import determine_reply

    with sessions() as db:
        live = db.get(LiveSession, session_id)
        after = determine_reply(db, live, "轻行椅的包装好收纳吗", expiry + timedelta(seconds=1))
        assert (after.action, after.reason_code, after.answer) == ("fallback", "fact_expired", None)
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    assert "comment_decisions" not in data(send(client, "GET", f"/admin/analytics/sessions/{session_id}", admin))


def test_product_withdrawal_revokes_dispatched_audio(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    path = f"/app/sessions/{session_id}"
    room_id = data(send(client, "GET", path, android))["room_id"]
    draft = send(client, "POST", "/products", android, {
        "room_id": room_id, "product": "轻行椅", "fact": "轻行椅含独立收纳袋。",
    })
    fact_path = f"/products/{data(draft, 201)['id']}"
    publish = send(client, "POST", fact_path + "/publish", android, etag=draft.headers["ETag"])
    data(publish)
    sessions = client.app.state.session_factory

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, subscription, candidate("eligible", utc_now(), "轻行椅怎么包装"))
        job = worker.claim_generation(sessions)
        worker.finish_generation(sessions, job, client.app.state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == job.task_id

        data(send(client, "POST", fact_path + "/withdraw", android, etag=publish.headers["ETag"]))
        cancelled = stream.receive_json()
        assert cancelled["type"] == "cancel" and cancelled["payload"]["status"] == "paused"
        assert cancelled["generation"] > play["generation"]
        media_path = f"/devices/media/{job.task_id}?task_id={job.task_id}"
        assert send(client, "GET", media_path, device).status_code == 404
