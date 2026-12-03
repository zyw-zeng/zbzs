from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.db import as_utc, utc_now
from app.models import AuthSession, Installation, RoomGrant, User
from app.ops_alert_state import OpsAlertEvent
from app.runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackReceipt, PlaybackTask, RuntimeWorker
from test_runtime import data, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, real_source_client, sample_audio


def test_prepare_restore_requires_explicit_postgresql_target(monkeypatch, capsys, tmp_path):
    from app import launch, prepare_restore

    path = tmp_path / "must-not-create.sqlite"
    monkeypatch.setenv("ZBZS_DATABASE_URL", f"sqlite:///{path.as_posix()}")
    assert prepare_restore.main(["--expect-database", "private-name", "--apply"]) == 2
    assert not path.exists()
    captured = capsys.readouterr()
    assert captured.out == "" and "private-name" not in captured.err and "PostgreSQL" in captured.err

    invoked = []
    monkeypatch.setattr(launch, "load_environment", lambda _: {"ZBZS_DATABASE_URL": "fixture-profile"})
    monkeypatch.setattr(launch, "run_module", lambda *args: invoked.append(args) or 0)
    assert launch.main(["run", "prepare_restore", "--expect-database", "restored"]) == 0
    assert invoked == [("app.prepare_restore", ["--expect-database", "restored"], {"ZBZS_DATABASE_URL": "fixture-profile"})]


def test_restore_preparation_fences_old_access_and_preserves_business_history(real_source_client):
    from app.prepare_restore import prepare_runtime

    client = real_source_client

    def login(client_type, username, password):
        return data(send(client, "POST", "/auth/login", payload={
            "username": username, "password": password, "client": client_type,
        }))

    admin = login("web", "platform-admin", "local-worker-admin-only")
    account = data(send(client, "POST", "/admin/users", admin["access_token"], {
        "username": "restore-fixture", "workspace_name": "还原联调", "valid_until": "2099-12-31",
    }), 201)
    web = login("web", account["username"], account["initial_password"])
    android = login("android", account["username"], account["initial_password"])
    access = android["access_token"]
    room = data(send(client, "POST", "/rooms", web["access_token"], {"room_key": ROOM_KEY, "label": "还原房间"}), 201)
    device = data(send(client, "POST", "/app/installations", access, {"installation_id": str(uuid4()), "label": "USB"}), 201)
    bearer = data(send(client, "POST", f"/app/installations/{device['id']}/token", access))["device_token"]
    payload = {"room_id": room["id"], "device_id": device["id"], "mode": "attended"}
    active = data(send(client, "POST", "/app/sessions", access, payload, key="restored-create"), 201)["id"]
    ready = data(send(client, "POST", "/app/sessions", access, payload), 201)["id"]
    ended = data(send(client, "POST", "/app/sessions", access, payload), 201)["id"]
    now = utc_now()
    future = now + timedelta(minutes=2)
    task, event_id, receipt_id = (str(uuid4()) for _ in range(3))
    audio_path = client.app.state.runtime_media / f"{task}.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio = sample_audio()
    audio_path.write_bytes(audio.wav)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        active_row = db.get(LiveSession, active)
        active_row.status = "active"
        active_row.started_at = now
        active_row.platform_session_id = PLATFORM_SESSION_ID
        active_row.generation = 7
        active_row.lease_id, active_row.source_owner = str(uuid4()), str(uuid4())
        active_row.source_expires_at = active_row.lease_expires_at = active_row.transfer_ready_at = future
        active_row.narration_enabled = True
        active_row.narration_next_at = future
        ended_row = db.get(LiveSession, ended)
        ended_row.status, ended_row.status_reason_code = "ended", "user_stopped"
        ended_row.generation, ended_row.ended_at, ended_row.stop_confirmation = 3, now, "device_ack"
        db.add(DeviceSignal(device_id=device["id"], workspace_id=account["workspace_id"], connection_id="old-socket",
                            usb_ready=True, seen_at=now))
        db.add(CommentEvent(id=event_id, session_id=active, text="验收评论", source="douyinlive", received_at=now,
                            decision="model_running", model_owner="old-worker", model_deadline=future, model_generation=7))
        db.flush()
        db.add(PlaybackTask(id=task, session_id=active, comment_id=event_id, generation=7, status="playing",
                            delivery_device_id=device["id"], answer="验收回答", faq_revision=1, config_revision=1,
                            audio_sha256="unused-in-offline-test", audio_size=len(audio.wav), duration_ms=audio.duration_ms,
                            generation_worker="old-worker", generation_expires_at=future, expires_at=future,
                            created_at=now, dispatched_at=now))
        db.flush()
        db.add(PlaybackReceipt(event_id=receipt_id, task_id=task, device_id=device["id"], ack_seq=1,
                               status="playing", received_at=now))
        db.add(RuntimeWorker(id="old-worker", started_at=now, seen_at=now, tts_configured=True, model_configured=False))
        db.add(OpsAlertEvent(id="old-alert", code="worker_not_online", scope_id="", payload={"count": 1}, opened_at=now,
                             next_attempt_at=future, attempts=2, last_attempt_at=now,
                             claim_id="old-claim", claim_expires_at=future))
        old_password = db.get(User, account["id"]).password_hash
        grant_id = db.scalar(select(RoomGrant.id).where(RoomGrant.workspace_id == account["workspace_id"]))

    expected = {"auth_sessions": 3, "live_sessions": 2, "playback_tasks": 1, "model_decisions": 1,
                "device_signals": 1, "worker_heartbeats": 1, "notification_episodes": 1}
    with sessions.begin() as db:
        assert prepare_runtime(db, utc_now(), apply=False) == expected
    with sessions.begin() as db:
        assert db.get(LiveSession, active).status == "active"
        assert all(row.revoked_at is None for row in db.scalars(select(AuthSession)))
        applied_at = utc_now()
        assert prepare_runtime(db, applied_at, apply=True) == expected
    with sessions.begin() as db:
        assert prepare_runtime(db, utc_now(), apply=True) == dict.fromkeys(expected, 0)
        for scene_id, generation in ((active, 8), (ready, 1)):
            row = db.get(LiveSession, scene_id)
            assert (row.status, row.generation, row.status_reason_code) == ("interrupted", generation, "backup_restored")
            assert as_utc(row.ended_at) == applied_at and row.stop_confirmation is None
            assert not any((row.lease_id, row.lease_expires_at, row.source_owner, row.source_expires_at,
                            row.transfer_ready_at, row.narration_enabled, row.narration_next_at))
        row = db.get(LiveSession, ended)
        assert (row.status, row.status_reason_code, row.generation, row.stop_confirmation) == (
            "ended", "user_stopped", 3, "device_ack",
        )
        assert as_utc(row.ended_at) == now
        assert db.get(LiveSession, active).platform_session_id == PLATFORM_SESSION_ID
        assert db.get(User, account["id"]).password_hash == old_password
        assert db.get(Installation, device["id"]).revoked_at is None
        assert db.get(RoomGrant, grant_id).revoked_at is None
        assert db.get(PlaybackReceipt, receipt_id).status == "playing"
        old_task = db.get(PlaybackTask, task)
        assert old_task.status == "stopped" and old_task.generation_worker is old_task.generation_expires_at is None
        old_event = db.get(CommentEvent, event_id)
        assert (old_event.decision, old_event.reason_code, old_event.text) == ("fallback", "model_cancelled", "验收评论")
        assert old_event.model_owner is old_event.model_deadline is None
        assert db.get(DeviceSignal, device["id"]) is None
        assert as_utc(db.get(RuntimeWorker, "old-worker").stopped_at) == applied_at
        episode = db.get(OpsAlertEvent, "old-alert")
        assert as_utc(episode.resolved_at) == applied_at and episode.attempts == 2 and episode.payload == {"count": 1}
        assert episode.claim_id is episode.claim_expires_at is None

    assert send(client, "GET", "/me", web["access_token"]).status_code == 401
    assert send(client, "POST", "/auth/refresh", payload={"refresh_token": android["refresh_token"]}).status_code == 401
    media = f"/devices/media/{task}?task_id={task}"
    assert send(client, "GET", media, bearer).status_code == 401
    assert audio_path.read_bytes() == audio.wav
    fresh = login("android", account["username"], account["initial_password"])["access_token"]
    new_bearer = data(send(client, "POST", f"/app/installations/{device['id']}/token", fresh))["device_token"]
    assert send(client, "GET", media, new_bearer).status_code == 404
    replayed = data(send(client, "POST", "/app/sessions", fresh, payload, key="restored-create"), 201)
    assert (replayed["id"], replayed["status"]) == (active, "interrupted")
    rejected = send(client, "POST", f"/app/sessions/{active}/controls", fresh, {
        "action": "resume", "expected_generation": replayed["generation"],
    })
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "session_state_conflict"
    new_scene = data(send(client, "POST", "/app/sessions", fresh, payload), 201)
    assert new_scene["id"] not in {active, ended, ready} and new_scene["status"] == "ready"
