from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.db import utc_now
from app.models import RoomGrant
from app.narration_runtime import NARRATION_ORIGIN
from app.runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackReceipt, PlaybackTask
from test_runtime import data, login, send
from test_worker import PLATFORM_SESSION_ID, provision, real_source_client


def admin_token(client):
    return login(client, "platform-admin", "local-worker-admin-only", "web")


def test_empty_pipeline_requires_android_and_scopes_reports(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    android, device, session_id = provision(client)
    path = f"/app/sessions/{session_id}/diagnostics"
    empty = data(send(client, "GET", path, android))
    assert empty["as_of"].endswith("+00:00")
    assert empty["source_state"] == "inactive" and empty["device_state"] == "missing"
    assert empty["usb_ready"] is False and empty["traces"] == []
    assert empty["last_device_at"] is empty["last_comment_at"] is empty["last_receipt_at"] is None
    assert send(client, "GET", path).status_code == 401
    assert send(client, "GET", path, admin).status_code == 403
    assert send(client, "GET", path, device).status_code == 401

    other = data(send(client, "POST", "/admin/users", admin, {
        "username": "other-pipeline-merchant", "workspace_name": "其他商户", "valid_until": "2099-12-31",
    }), 201)
    android_other = login(client, other["username"], other["initial_password"], "android")
    web_other = login(client, other["username"], other["initial_password"], "web")
    assert send(client, "GET", path, android_other).status_code == 404
    assert send(client, "GET", path, web_other).status_code == 401
    assert send(client, "GET", f"/app/sessions/{session_id}", android_other).status_code == 404
    assert send(client, "GET", f"/reports/sessions/{session_id}", web_other).status_code == 404


def test_pipeline_reports_bound_installation_revocation_without_erasing_history(real_source_client):
    client = real_source_client
    android, _, scene_id = provision(client)
    admin = admin_token(client)
    scene = data(send(client, "GET", f"/app/sessions/{scene_id}", android))
    original_id = scene["device_id"]
    spare_id = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "备用终端",
    }), 201)["id"]
    history_id = data(send(client, "POST", "/app/sessions", android, {
        "room_id": scene["room_id"], "device_id": spare_id, "mode": "attended",
    }), 201)["id"]
    now = utc_now()
    spare_at = now - timedelta(milliseconds=50)
    with client.app.state.session_factory.begin() as db:
        original = db.get(LiveSession, scene_id)
        original.status, original.started_at = "active", now
        original.lease_expires_at = now + timedelta(seconds=30)
        history = db.get(LiveSession, history_id)
        history.status, history.started_at, history.ended_at = "ended", now - timedelta(minutes=2), now
        history.stop_confirmation = "device_ack"
        for device_id, received_at in ((original_id, now), (spare_id, spare_at)):
            db.add(DeviceSignal(device_id=device_id, workspace_id=original.workspace_id, connection_id=str(uuid4()),
                                seen_at=received_at, usb_ready=True, route="private-device-route"))

    assert data(send(client, "POST", f"/app/installations/{original_id}/revoke", android, {
        "reason": "隔离设备停用",
    }))["status"] == "revoked"
    for prefix, token in (("/reports", android), ("/admin/analytics", admin)):
        reply = send(client, "GET", f"{prefix}/sessions/{scene_id}", token)
        detail = data(reply)
        assert detail["status"] == "stopping" and detail["status_reason_code"] == "installation_revoked"
        snapshot = detail["pipeline"]
        assert snapshot["device_state"] == "revoked" and not snapshot["usb_ready"]
        assert snapshot["last_device_at"] == now.isoformat()
        assert not snapshot["playback"]["available"] and snapshot["playback"]["current_task_status"] is None
        assert "private-device-route" not in reply.text

        history = data(send(client, "GET", f"{prefix}/sessions/{history_id}", token))
        assert history["stop_confirmation"] == "device_ack"
        assert history["pipeline"]["device_state"] == "online" and history["pipeline"]["usb_ready"]
        assert history["pipeline"]["last_device_at"] == spare_at.isoformat()

    with client.app.state.session_factory.begin() as db:
        db.delete(db.get(DeviceSignal, original_id))
    diagnostics = data(send(client, "GET", f"/app/sessions/{scene_id}/diagnostics", android))
    assert diagnostics["device_state"] == "revoked" and diagnostics["last_device_at"] is None
    assert not diagnostics["usb_ready"]


def test_pipeline_uses_only_observed_same_device_stages_and_excludes_text(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    android, _, session_id = provision(client)
    other_device = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "另一终端",
    }), 201)["id"]
    now = utc_now()
    base = now - timedelta(seconds=30)
    complete_id, incomplete_id = str(uuid4()), str(uuid4())
    complete_task, incomplete_task = str(uuid4()), str(uuid4())
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        row = db.get(LiveSession, session_id)
        row.status = "active"
        row.started_at = base
        row.platform_session_id = PLATFORM_SESSION_ID
        row.source_owner = str(uuid4())
        row.source_expires_at = now + timedelta(seconds=40)
        db.add(DeviceSignal(device_id=row.device_id, workspace_id=row.workspace_id, connection_id=str(uuid4()),
                            seen_at=now, usb_ready=True, route="private-usb-route"))
        for event_id, received, source_at, source in (
            (complete_id, base, base - timedelta(seconds=1), "douyinlive"),
            (incomplete_id, base + timedelta(seconds=2), None, "douyinlive"),
            *((str(uuid4()), base - timedelta(seconds=offset), None, "douyinlive") for offset in range(3, 7)),
            (str(uuid4()), now, None, NARRATION_ORIGIN),
        ):
            db.add(CommentEvent(id=event_id, session_id=row.id, text="private-original-comment", source=source,
                                source_at=source_at, received_at=received, decision="queued", reason_code="faq_match"))
        db.flush()
        for task_id, event_id, queued in ((complete_task, complete_id, base + timedelta(milliseconds=100)),
                                          (incomplete_task, incomplete_id, base + timedelta(seconds=3))):
            db.add(PlaybackTask(id=task_id, comment_id=event_id, session_id=row.id, generation=0, status="completed",
                                answer="private-approved-answer", faq_revision=1, config_revision=1,
                                expires_at=now, created_at=queued, audio_sha256="", audio_size=0, duration_ms=0,
                                generation_started_at=base + timedelta(milliseconds=200) if task_id == complete_task else None,
                                audio_ready_at=base + timedelta(milliseconds=600) if task_id == complete_task else None,
                                dispatched_at=base + timedelta(milliseconds=800) if task_id == complete_task else None))
        db.flush()
        for task_id, seen_device, seq, status, seen in (
            (complete_task, row.device_id, 1, "accepted", base + timedelta(seconds=1)),
            (complete_task, row.device_id, 2, "playing", base + timedelta(milliseconds=1250)),
            (complete_task, row.device_id, 3, "completed", base + timedelta(milliseconds=1850)),
            (incomplete_task, other_device, 1, "playing", now - timedelta(seconds=1)),
            (incomplete_task, row.device_id, 1, "completed", now + timedelta(seconds=20)),
        ):
            db.add(PlaybackReceipt(event_id=str(uuid4()), task_id=task_id, device_id=seen_device,
                                   ack_seq=seq, status=status, received_at=seen))

    reply = send(client, "GET", f"/app/sessions/{session_id}/diagnostics", android)
    snapshot = data(reply)
    assert snapshot["source_state"] == "connected" and snapshot["device_state"] == "online" and snapshot["usb_ready"]
    assert snapshot["last_device_at"] == now.isoformat()
    assert snapshot["last_comment_at"] == (base + timedelta(seconds=2)).isoformat()
    assert snapshot["last_receipt_at"] == (base + timedelta(milliseconds=1850)).isoformat()
    assert len(snapshot["traces"]) == 5
    incomplete, complete, *_ = snapshot["traces"]
    assert complete == {
        "event_id": complete_id, "source_at": (base - timedelta(seconds=1)).isoformat(),
        "received_at": base.isoformat(), "decision": "queued", "reason_code": "faq_match",
        "task_id": complete_task, "task_status": "completed", "queued_at": (base + timedelta(milliseconds=100)).isoformat(),
        "generation_started_at": (base + timedelta(milliseconds=200)).isoformat(),
        "audio_ready_at": (base + timedelta(milliseconds=600)).isoformat(),
        "dispatched_at": (base + timedelta(milliseconds=800)).isoformat(),
        "accepted_at": (base + timedelta(seconds=1)).isoformat(), "playing_at": (base + timedelta(milliseconds=1250)).isoformat(),
        "completed_at": (base + timedelta(milliseconds=1850)).isoformat(), "receive_to_play_ms": 1250,
    }
    assert incomplete["event_id"] == incomplete_id and incomplete["task_status"] == "completed"
    assert all(incomplete[key] is None for key in ("source_at", "generation_started_at", "audio_ready_at", "dispatched_at",
                                                     "accepted_at", "playing_at", "completed_at", "receive_to_play_ms"))
    assert snapshot["traces"][2]["task_id"] is None
    assert "private-" not in reply.text

    merchant = data(send(client, "GET", f"/reports/sessions/{session_id}", android))
    assert merchant["pipeline"]["traces"] == snapshot["traces"] and "comment_decisions" in merchant
    admin_reply = send(client, "GET", f"/admin/analytics/sessions/{session_id}", admin)
    detail = data(admin_reply)
    assert detail["pipeline"]["traces"] == snapshot["traces"] and "comment_decisions" not in detail
    assert "private-" not in admin_reply.text


def test_live_playback_snapshot_fences_old_tasks_and_keeps_history_read_only(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client)
    sessions = client.app.state.session_factory
    other_device = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "另一终端",
    }), 201)["id"]
    now = utc_now()
    with sessions.begin() as db:
        scene = db.get(LiveSession, session_id)
        scene.status = "active"
        scene.generation = 1
        scene.started_at = now - timedelta(minutes=1)
        scene.platform_session_id = PLATFORM_SESSION_ID
        scene.source_owner, scene.lease_id = str(uuid4()), str(uuid4())
        scene.source_expires_at = scene.lease_expires_at = now + timedelta(minutes=1)
        device_id = scene.device_id
        db.add(DeviceSignal(device_id=device_id, workspace_id=scene.workspace_id, connection_id=str(uuid4()),
                            seen_at=now, usb_ready=True, route="USB"))
        tasks = []
        for status, generation, age in (("ready", 1, 60), ("playing", 0, 60),
                                        ("accepted", 1, -1), ("completed", 1, 60)):
            event = CommentEvent(id=str(uuid4()), session_id=session_id, source="douyinlive", text="private-comment",
                                 received_at=now - timedelta(seconds=3), decision="queued")
            db.add(event)
            db.flush()
            task = PlaybackTask(id=str(uuid4()), session_id=session_id, comment_id=event.id, status=status,
                                generation=generation, kind="reply", answer="private-answer",
                                faq_revision=1, config_revision=1, created_at=event.received_at,
                                expires_at=now + timedelta(seconds=age), audio_sha256="", audio_size=0, duration_ms=0)
            db.add(task)
            tasks.append(task.id)
        db.flush()
        for task_id, ack_device, sequence, status, offset in (
            (tasks[3], device_id, 1, "completed", -2),
            (tasks[3], other_device, 1, "playing", -1),
            (tasks[3], device_id, 2, "stopped", 60),
            (tasks[1], device_id, 1, "playing", -1),
        ):
            db.add(PlaybackReceipt(event_id=str(uuid4()), task_id=task_id, device_id=ack_device, ack_seq=sequence,
                                   status=status, received_at=now + timedelta(seconds=offset)))

    path = f"/app/sessions/{session_id}"
    report = f"/reports/sessions/{session_id}"
    snapshot = data(send(client, "GET", path, android))["playback"]
    assert snapshot == {
        "as_of": snapshot["as_of"], "available": True, "pending_tasks": 1, "current_task_kind": None,
        "current_task_status": None, "last_receipt_status": "completed",
        "last_receipt_at": (now - timedelta(seconds=2)).isoformat(),
    }
    detail = data(send(client, "GET", report, android))
    assert detail["pipeline"]["last_receipt_at"] == (now - timedelta(seconds=1)).isoformat()
    assert detail["pipeline"]["playback"]["last_receipt_at"] == snapshot["last_receipt_at"]

    for gate in ("shadow", "route", "heartbeat", "lease", "source", "grant", "generation"):
        with sessions.begin() as db:
            scene = db.get(LiveSession, session_id)
            signal = db.get(DeviceSignal, device_id)
            grant = db.scalars(select(RoomGrant).where(RoomGrant.workspace_id == scene.workspace_id)).one()
            scene.mode = "shadow" if gate == "shadow" else "attended"
            signal.usb_ready = gate != "route"
            signal.seen_at = utc_now() - timedelta(seconds=5 if gate == "heartbeat" else 0)
            scene.lease_expires_at = now - timedelta(seconds=1) if gate == "lease" else now + timedelta(minutes=1)
            scene.source_expires_at = now - timedelta(seconds=1) if gate == "source" else now + timedelta(minutes=1)
            grant.allow_playback = gate != "grant"
            if gate == "generation":
                scene.status = "paused"
                scene.generation += 1
        detail = data(send(client, "GET", report, android))
        fenced = detail["pipeline"]["playback"]
        assert fenced == {
            "as_of": fenced["as_of"], "available": False, "pending_tasks": 0,
            "current_task_kind": None, "current_task_status": None, "last_receipt_status": None, "last_receipt_at": None,
        }
        assert detail["pipeline"]["last_receipt_at"] == (now - timedelta(seconds=1)).isoformat()
        with sessions() as db:
            assert db.get(LiveSession, session_id).status == ("paused" if gate == "generation" else "active")
