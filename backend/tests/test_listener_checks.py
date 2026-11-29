from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.db import utc_now
from app.models import IdempotencyRecord
from app.runtime_models import PlaybackReceipt
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import real_source_client


def test_listener_checks_preserve_independent_observations_and_device_receipts(real_source_client):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, web, android, room = open_room(client, admin, "listener-merchant")
    _, _, other_android, other_room = open_room(client, admin, "listener-other")
    state = client.app.state
    sessions = state.session_factory
    now = utc_now()
    with sessions.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        other = authenticate_token(db, other_android, state.settings)
        device, delivered_device = add_devices(db, actor)
        other_device, _ = add_devices(db, other)
        scene = add_scene(db, actor, room, device, now - timedelta(minutes=20))
        scene.ended_at = now - timedelta(minutes=5)
        reply_task = reply(db, scene, now - timedelta(minutes=10), device=delivered_device)
        receipt(db, reply_task, delivered_device, 1800, status="completed")
        narration = reply(db, scene, now - timedelta(minutes=9), device=delivered_device,
                          status="stopped", kind="narration", source="internal_narration")
        receipt(db, narration, device, 1200, status="completed")  # An ACK from a different device is not a delivery fact.
        legacy = reply(db, scene, now - timedelta(minutes=12), device=delivered_device, status="completed")
        legacy.dispatched_at = None
        receipt(db, legacy, delivered_device, 1100, status="completed")
        redacted_code_task = reply(db, scene, now - timedelta(minutes=13), device=delivered_device, status="failed")
        db.add(PlaybackReceipt(event_id=str(uuid4()), task_id=redacted_code_task.id, device_id=delivered_device,
                               ack_seq=1, status="failed", received_at=now, error_code="private-imported-reason"))
        queued = reply(db, scene, now - timedelta(minutes=7), device=delivered_device, status="queued")
        queued.dispatched_at = None
        other_scene = add_scene(db, other, other_room, other_device, now - timedelta(minutes=20))
        foreign_task = reply(db, other_scene, now - timedelta(minutes=10), device=other_device, status="dispatched")
        scene_id, reply_id, narration_id, legacy_id, queued_id, foreign_id = (
            scene.id, reply_task.id, narration.id, legacy.id, queued.id, foreign_task.id,
        )
        redacted_code_id = redacted_code_task.id

    path = f"/reports/sessions/{scene_id}/listener-checks"
    admin_path = f"/admin/analytics/sessions/{scene_id}/listener-checks"
    base_response = send(client, "GET", path, android)
    initial = data(base_response)
    assert base_response.headers["Cache-Control"] == "private, no-store"
    assert initial["session_id"] == scene_id and initial["source"] == "douyinlive" and initial["as_of"]
    assert [item["task_id"] for item in initial["items"]] == [narration_id, reply_id, legacy_id, redacted_code_id]
    by_id = {item["task_id"]: item for item in initial["items"]}
    assert by_id[reply_id]["device_completed_at"] and by_id[reply_id]["latest_check"] is None
    assert by_id[narration_id]["kind"] == "narration" and by_id[narration_id]["device_completed_at"] is None
    assert by_id[legacy_id]["dispatched_at"] is None and by_id[legacy_id]["device_completed_at"]
    assert by_id[narration_id]["device_terminal_receipt"] is None
    for completed_id in (reply_id, legacy_id):
        completed = by_id[completed_id]
        assert completed["device_terminal_receipt"] == {
            "status": "completed", "received_at": completed["device_completed_at"], "error_code": None,
        }
    redacted_code = by_id[redacted_code_id]["device_terminal_receipt"]
    assert redacted_code["error_code"] is None and redacted_code["status"] == "failed"
    assert "private-imported-reason" not in base_response.text
    baseline = data(send(client, "GET", "/reports/dashboard", web))["summary"]["reply_count"]
    assert baseline == 2

    submitted = {
        "task_id": reply_id, "result": "partial", "observed_at": (now - timedelta(minutes=10)).isoformat(),
        "delay_ms": 1250,
        "device_label": "private-listener-device", "note": "private-listener-description",
    }
    device_token = data(send(client, "POST", f"/app/installations/{device}/token", android))["device_token"]
    wrong_audience = send(client, "POST", path, device_token, submitted)
    assert wrong_audience.status_code == 401 and wrong_audience.json()["error"]["code"] == "invalid_audience"
    assert send(client, "POST", path, other_android, submitted).status_code == 404
    assert send(client, "POST", path, admin, submitted).status_code == 403
    assert send(client, "POST", path, android, {**submitted, "task_id": foreign_id}).status_code == 404
    queued_attempt = send(client, "POST", path, android, {**submitted, "task_id": queued_id})
    assert queued_attempt.status_code == 409 and queued_attempt.json()["error"]["code"] == "task_not_dispatched"
    assert send(client, "POST", path, web, {**submitted, "result": "not_audible"}).status_code == 422
    assert send(client, "POST", path, web, {**submitted, "observed_at": (now + timedelta(days=1)).isoformat()}).status_code == 422
    assert send(client, "GET", admin_path, web).status_code == 403

    response = send(client, "POST", path, android, submitted, key="observed-listener")
    created = data(response, 201)
    assert created["task_id"] == reply_id and created["result"] == "partial"
    assert created["delay_ms"] == submitted["delay_ms"]
    assert datetime.fromisoformat(created["observed_at"]) == datetime.fromisoformat(submitted["observed_at"])
    assert response.headers["Cache-Control"] == "private, no-store" and "private-listener" not in response.text
    replay = send(client, "POST", path, android, submitted, key="observed-listener")
    assert data(replay, 201) == created and replay.headers["Idempotency-Replayed"] == "true"
    assert replay.headers["Cache-Control"] == "private, no-store"
    assert send(client, "POST", path, android, {**submitted, "result": "audible"}, key="observed-listener").status_code == 409

    web_item, = data(send(client, "GET", f"{path}?task_id={reply_id}", web))["items"]
    admin_view = send(client, "GET", f"{admin_path}?task_id={reply_id}", admin)
    admin_item, = data(admin_view)["items"]
    observation = {field: value for field, value in created.items() if field != "task_id"}
    assert web_item["latest_check"] == {**observation, "device_label": submitted["device_label"], "note": submitted["note"]}
    assert admin_item["latest_check"] == observation and "private-listener" not in admin_view.text
    assert web_item["check_count"] == admin_item["check_count"] == 1
    assert web_item["device_terminal_receipt"] == admin_item["device_terminal_receipt"] == by_id[reply_id]["device_terminal_receipt"]

    corrected = data(send(client, "POST", path, web, {"task_id": reply_id, "result": "partial", "delay_ms": 0}), 201)
    assert corrected["observed_at"] == corrected["recorded_at"] and corrected["delay_ms"] == 0
    narration_check = data(send(client, "POST", path, web, {"task_id": narration_id, "result": "not_audible",
                                                            "note": submitted["note"]}), 201)
    reply_result, = data(send(client, "GET", f"{path}?task_id={reply_id}", web))["items"]
    assert reply_result["check_count"] == 2 and reply_result["latest_check"]["id"] == corrected["id"]
    assert reply_result["device_completed_at"] == by_id[reply_id]["device_completed_at"]
    assert reply_result["device_terminal_receipt"] == by_id[reply_id]["device_terminal_receipt"]
    narration_result, = data(send(client, "GET", f"{path}?task_id={narration_id}", android))["items"]
    assert narration_result["latest_check"]["id"] == narration_check["id"] and narration_result["device_completed_at"] is None
    assert narration_result["latest_check"]["note"] == submitted["note"]
    admin_response = send(client, "GET", f"{admin_path}?task_id={narration_id}", admin)
    redacted, = data(admin_response)["items"]
    assert redacted["latest_check"]["result"] == "not_audible" and "private-listener" not in admin_response.text
    assert not {"note", "device_label"} & redacted["latest_check"].keys()
    assert data(send(client, "GET", "/reports/dashboard", web))["summary"]["reply_count"] == baseline
    with sessions() as db:
        record, = db.scalars(select(IdempotencyRecord).where(IdempotencyRecord.key == "observed-listener")).all()
        assert record.result["id"] == created["id"] and "private-listener" not in str(record.result)
