from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import event

from app import listener_checks, runtime_stream
from app.db import utc_now
from app.listener_check_models import ListenerCheck
from app.runtime_models import CommentEvent, PlaybackReceipt
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import real_source_client


def stamp(value):
    return datetime.fromisoformat(value) if value is not None else None


def test_exact_old_task_evidence_is_scoped_and_redacted(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, web, android, room_id = open_room(client, admin, "evidence-owner")
    _, outsider, other_android, other_room = open_room(client, admin, "evidence-other")
    now = utc_now()
    monkeypatch.setattr(listener_checks, "utc_now", lambda: now)
    state = client.app.state
    incoming = now - timedelta(hours=2)
    tick = timedelta(milliseconds=1)
    latest_id = str(uuid4())
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        outside = authenticate_token(db, other_android, state.settings)
        current, delivered = add_devices(db, actor)
        outside_device, _ = add_devices(db, outside)
        scene = add_scene(db, actor, room_id, current, incoming - timedelta(minutes=10))
        scene.ended_at = incoming + timedelta(minutes=10)
        target = reply(db, scene, incoming, device=delivered, status="stopped")
        target.generation = 3
        target.voice_profile_id = "private-voice-profile"
        target.generation_started_at = incoming + 200 * tick
        target.audio_ready_at = incoming + 300 * tick
        target.dispatched_at = incoming + 600 * tick
        target.duration_ms = 1200
        trigger = db.get(CommentEvent, target.comment_id)
        trigger.source_at = incoming - timedelta(seconds=1)
        trigger.received_at = incoming + 900 * tick
        trigger.reason_code = "faq_match"
        trigger.source_message_id = "private-upstream-message"
        trigger.evidence = {"type": "faq", "private": "private-raw-evidence"}
        receipt(db, target, current, 750, status="accepted")
        receipt(db, target, current, 950, status="playing", seq=2)
        receipt(db, target, delivered, 400, status="accepted")
        receipt(db, target, delivered, 800, status="accepted", seq=2)
        receipt(db, target, delivered, 850, status="playing", seq=3)
        receipt(db, target, delivered, 1400, status="playing", seq=4)
        receipt(db, target, delivered, 1500, status="playing", seq=5)
        receipt(db, target, delivered, 2100, status="completed", seq=8)
        for device, receipt_id, status, reason, elapsed, seq in (
            (current, "wrong-device", "stopped", "already_started", 950 * tick, 3),
            (delivered, "before-dispatch", "failed", "device_busy", 500 * tick, 9),
            (delivered, "z-first-terminal", "stopped", "locally_disarmed", 1700 * tick, 6),
            (delivered, "a-second-terminal", "failed", "device_busy", 1700 * tick, 7),
            (delivered, "future", "expired", "expired", now - incoming + tick, 10),
        ):
            db.add(PlaybackReceipt(event_id=receipt_id, task_id=target.id, device_id=device, ack_seq=seq,
                                   status=status, received_at=incoming + elapsed, error_code=reason))

        for index in range(1, 8):
            reply(db, scene, incoming + timedelta(minutes=index), device=current, status="dispatched")
        outside_scene = add_scene(db, outside, other_room, outside_device, incoming)
        foreign = reply(db, outside_scene, incoming, device=outside_device, status="dispatched")
        undispatched = reply(db, scene, incoming, device=delivered, status="queued")
        undispatched.dispatched_at = None

        for check_id, observed, recorded, result, delay in (
            (str(uuid4()), incoming + 3 * tick, incoming + 60 * tick, "audible", 900),
            (latest_id, incoming + 4 * tick, incoming + 40 * tick, "partial", 800),
            (str(uuid4()), now + tick, now + tick, "not_audible", None),
        ):
            db.add(ListenerCheck(id=check_id, task_id=target.id, recorded_by=actor.user_id,
                                 observed_at=observed, recorded_at=recorded, result=result, delay_ms=delay,
                                 device_label="private-listener-device", note="private-listener-note"))
        scene_id, task_id, event_id = scene.id, target.id, trigger.id
        foreign_scene_id, foreign_task_id, undispatched_id = outside_scene.id, foreign.id, undispatched.id
        excluded_ids = (current, delivered, actor.user_id, scene.platform_session_id, room_id, latest_id)

    path = f"/reports/sessions/{scene_id}/tasks/{task_id}/evidence"
    admin_path = f"/admin/analytics/sessions/{scene_id}/tasks/{task_id}/evidence"
    assert send(client, "GET", path).status_code == 401
    assert send(client, "GET", path, admin).status_code == 403
    assert send(client, "GET", admin_path, web).status_code == 403
    assert send(client, "GET", path, outsider).status_code == 404
    assert send(client, "GET", path.replace(task_id, foreign_task_id), web).status_code == 404
    assert send(client, "GET", admin_path.replace(scene_id, foreign_scene_id), admin).status_code == 404
    assert send(client, "GET", path.replace(task_id, undispatched_id), web).status_code == 404

    def assert_safe_binds(_connection, _cursor, _statement, parameters, *_):
        values = parameters.values() if isinstance(parameters, dict) else parameters
        assert not any(isinstance(value, str) and "\0" in value for value in values)

    listener_path = f"/reports/sessions/{scene_id}/listener-checks"
    event.listen(state.engine, "before_cursor_execute", assert_safe_binds)
    try:
        for prefix, token in ((path, web), (admin_path, admin)):
            missing_scene = send(client, "GET", prefix.replace(scene_id, "invalid%00scene"), token)
            missing_task = send(client, "GET", prefix.replace(task_id, "invalid%00task"), token)
            assert missing_scene.status_code == 404 and missing_scene.json()["error"]["code"] == "session_not_found"
            assert missing_task.status_code == 404 and missing_task.json()["error"]["code"] == "listener_task_not_found"
        missing_task = send(client, "GET", listener_path + "?task_id=invalid%00task", web)
        assert missing_task.status_code == 404 and missing_task.json()["error"]["code"] == "listener_task_not_found"
        missing_task = send(client, "POST", listener_path, web, {"task_id": "invalid\0task", "result": "audible"})
        assert missing_task.status_code == 404 and missing_task.json()["error"]["code"] == "listener_task_not_found"
    finally:
        event.remove(state.engine, "before_cursor_execute", assert_safe_binds)

    response = send(client, "GET", path, web)
    evidence = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert data(send(client, "GET", path, android)) == evidence
    assert data(send(client, "GET", admin_path, admin)) == evidence
    assert "private-" not in response.text and all(identity not in response.text for identity in excluded_ids)
    assert set(evidence) == {"schema_version", "as_of", "scene", "task", "trigger", "device", "listener"}
    assert evidence["schema_version"] == 1 and stamp(evidence["as_of"]) == now
    assert set(evidence["scene"]) == {"id", "source", "mode", "status", "started_at", "ended_at"}
    assert evidence["scene"]["id"] == scene_id and evidence["scene"]["source"] == "douyinlive"
    assert set(evidence["task"]) == {"id", "kind", "status", "generation", "queued_at", "generation_started_at",
                                     "audio_ready_at", "dispatched_at", "expires_at", "duration_ms"}
    task_data = evidence["task"]
    assert (task_data["id"], task_data["kind"], task_data["status"], task_data["generation"], task_data["duration_ms"]) == (
        task_id, "reply", "stopped", 3, 1200,
    )
    assert [stamp(task_data[key]) for key in ("queued_at", "generation_started_at", "audio_ready_at", "dispatched_at", "expires_at")] == [
        incoming, incoming + 200 * tick, incoming + 300 * tick, incoming + 600 * tick, incoming + timedelta(seconds=12),
    ]
    trigger_data = evidence["trigger"]
    assert set(trigger_data) == {"event_id", "source_at", "received_at", "decision", "reason_code"}
    assert (trigger_data["event_id"], trigger_data["decision"], trigger_data["reason_code"]) == (event_id, "queued", "faq_match")
    assert stamp(trigger_data["source_at"]) == incoming - timedelta(seconds=1)
    assert stamp(trigger_data["received_at"]) == incoming + 900 * tick
    assert [stamp(evidence["device"][stage]) for stage in ("accepted_at", "playing_at", "completed_at")] == [
        incoming + 800 * tick, incoming + 1400 * tick, incoming + 2100 * tick,
    ]
    assert evidence["device"]["receive_to_play_ms"] == 500
    terminal = evidence["device"]["terminal_receipt"]
    assert set(terminal) == {"status", "received_at", "error_code"}
    assert terminal["status"] == "stopped" and terminal["error_code"] == "locally_disarmed"
    assert stamp(terminal["received_at"]) == incoming + 1700 * tick
    assert evidence["listener"]["check_count"] == 2
    check = evidence["listener"]["latest_check"]
    assert set(check) == {"result", "observed_at", "recorded_at", "delay_ms"}
    assert (check["result"], check["delay_ms"]) == ("partial", 800)
    assert stamp(check["observed_at"]) == incoming + 4 * tick and stamp(check["recorded_at"]) == incoming + 40 * tick

    with state.session_factory.begin() as db:
        db.get(CommentEvent, event_id).text = ""
    assert data(send(client, "GET", path, web)) == evidence


def test_legacy_and_narration_task_evidence_keeps_independent_stages(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, web, android, room_id = open_room(client, admin, "evidence-legacy")
    now = utc_now()
    monkeypatch.setattr(listener_checks, "utc_now", lambda: now)
    state = client.app.state
    queued = now - timedelta(minutes=10)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        device, other = add_devices(db, actor)
        scene = add_scene(db, actor, room_id, device, queued)
        scene.source = "fixture"
        legacy = reply(db, scene, queued, status="completed")
        legacy.dispatched_at = None
        legacy.audio_ready_at = now + timedelta(seconds=1)
        receipt(db, legacy, other, 800, status="completed")
        receipt(db, legacy, device, 12_000, status="playing")  # Exact expiry is too late for a start.
        receipt(db, legacy, device, 12_900, status="completed", seq=2)
        narration = reply(db, scene, queued, device=device, status="playing", kind="narration", source="internal_narration")
        receipt(db, narration, device, 1100, status="accepted")
        receipt(db, narration, device, 1200, status="playing", seq=2)
        receipt(db, narration, device, 601_000, status="completed", seq=3)
        shadow = add_scene(db, actor, room_id, other, queued, mode="shadow")
        shadow_task = reply(db, shadow, queued, device=other, status="dispatched")
        scene_id, legacy_id, narration_id, shadow_id, shadow_task_id = scene.id, legacy.id, narration.id, shadow.id, shadow_task.id

    path = f"/reports/sessions/{scene_id}/tasks"
    legacy = data(send(client, "GET", f"{path}/{legacy_id}/evidence", web))
    assert legacy["scene"]["source"] == "fixture" and legacy["task"]["dispatched_at"] is None
    assert legacy["task"]["audio_ready_at"] is None
    assert legacy["device"]["accepted_at"] is None and legacy["device"]["playing_at"] is None
    assert stamp(legacy["device"]["completed_at"]) == queued + timedelta(milliseconds=12_900)
    assert legacy["device"]["terminal_receipt"] == {
        "status": "completed", "received_at": legacy["device"]["completed_at"], "error_code": None,
    }
    assert legacy["device"]["receive_to_play_ms"] is None
    assert legacy["listener"] == {"check_count": 0, "latest_check": None}

    narration = data(send(client, "GET", f"{path}/{narration_id}/evidence", web))
    assert narration["task"]["kind"] == "narration" and narration["trigger"] is None
    assert stamp(narration["device"]["accepted_at"]) == queued + timedelta(milliseconds=1100)
    assert stamp(narration["device"]["playing_at"]) == queued + timedelta(milliseconds=1200)
    assert narration["device"]["completed_at"] is None and narration["device"]["receive_to_play_ms"] is None
    assert narration["device"]["terminal_receipt"] is None
    assert send(client, "GET", f"/reports/sessions/{shadow_id}/tasks/{shadow_task_id}/evidence", web).status_code == 404


def test_accepted_ack_only_persists_reason_for_its_own_status(real_source_client):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, _, android, room = open_room(client, admin, "terminal-receipt-ack")
    state = client.app.state
    cases = (
        ("dispatched", "stopped", "stopped", "stopped"),
        ("dispatched", "stopped", "already_started", "already_started"),
        ("accepted", "failed", "device_busy", "device_busy"),
        ("playing", "failed", "media_or_usb_error", "media_or_usb_error"),
        ("dispatched", "expired", "expired", "expired"),
        ("playing", "completed", "device_busy", None),
        ("dispatched", "accepted", "expired", None),
        ("dispatched", "failed", "private-device-error\0", None),
        ("dispatched", "failed", {"error": "device_busy"}, None),
        ("dispatched", "expired", "media_or_usb_error", None),
        ("dispatched", "stopped", "audio_focus_unavailable", "audio_focus_unavailable"),
    )
    now = utc_now()
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        device, _ = add_devices(db, actor)
        scene = add_scene(db, actor, room, device, now, source="fixture")
        scene.status = "active"
        scene.ended_at = None
        scene.lease_id = "lease-for-terminal-receipt"
        scene.lease_expires_at = now + timedelta(minutes=1)
        for current, incoming, reason, expected in cases:
            task = reply(db, scene, now, device=device, status=current)
            task.generation = scene.generation
            event_id = str(uuid4())
            message = {"session_id": scene.id, "generation": scene.generation, "lease_id": scene.lease_id,
                       "task_id": task.id, "event_id": event_id, "ack_seq": 1,
                       "payload": {"status": incoming, "error_code": reason}}
            runtime_stream.acknowledge(db, scene, device, message, now)
            stored = db.get(PlaybackReceipt, event_id)
            assert (stored.status, stored.error_code) == (incoming, expected)
            assert task.status == incoming
        assert scene.status == "paused" and scene.status_reason_code == "audio_focus_unavailable"
