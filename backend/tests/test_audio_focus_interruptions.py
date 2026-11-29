from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import worker
from app.db import iso, utc_now
from app.runtime_models import LiveIncident, LiveSession, PlaybackReceipt, PlaybackTask
from test_operations import admin_token
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, SECOND_QUESTION, candidate, provision, real_source_client, sample_audio


def device_heartbeat(stream):
    stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
    return stream.receive_json()


def playback_ack(play, sequence, status, error_code=None, **overrides):
    payload = {"status": status}
    if error_code is not None:
        payload["error_code"] = error_code
    scope = {key: play[key] for key in ("session_id", "task_id", "generation", "lease_id")}
    return {"v": 1, "type": "playback_ack", **scope, "event_id": str(uuid4()), "ack_seq": sequence,
            "payload": payload, **overrides}


@pytest.mark.parametrize("usb_lost", [True, False], ids=["usb-unready", "media-only"])
def test_media_failure_gives_following_usb_update_priority_over_next_play(real_source_client, usb_lost):
    client = real_source_client
    android, device, scene_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{scene_id}"
    room_id = data(send(client, "GET", path, android))["room_id"]
    faq = send(client, "POST", "/faq", android,
               {"room_id": room_id, "question": SECOND_QUESTION, "answer": "请平放。"})
    data(send(client, "POST", f"/faq/{data(faq, 201)['id']}/publish", android, etag=faq.headers["ETag"]))

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"

        worker.record_comment(sessions, subscription, candidate("before-output-failure", utc_now()))
        first = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, first, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == first.task_id
        stream.send_json(playback_ack(play, 1, "accepted"))
        stream.send_json(playback_ack(play, 2, "playing"))
        assert device_heartbeat(stream)["type"] == "lease"

        worker.record_comment(sessions, subscription, candidate("queued-at-output-failure", utc_now(), SECOND_QUESTION))
        waiting = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, waiting, state.runtime_media, audio=sample_audio())
        with sessions() as db:
            assert db.get(PlaybackTask, waiting.task_id).status == "ready"

        failed = playback_ack(play, 3, "failed", "media_or_usb_error")
        stream.send_json(failed)
        if usb_lost:
            stream.send_json({"v": 1, "type": "route_status", "payload": {"usb_ready": False, "route": "USB"}})
        next_frame = stream.receive_json()
        with sessions() as db:
            original = db.get(PlaybackTask, first.task_id)
            receipt = db.get(PlaybackReceipt, failed["event_id"])
            assert (original.status, receipt.status, receipt.error_code) == ("failed", "failed", "media_or_usb_error")
            if usb_lost:
                assert next_frame["type"] == "cancel" and next_frame["payload"]["status_reason_code"] == "usb_unavailable"
                waiting_task = db.get(PlaybackTask, waiting.task_id)
                assert waiting_task.status == "stopped" and waiting_task.dispatched_at is None
            else:
                assert next_frame["type"] == "play" and next_frame["task_id"] == waiting.task_id
                assert db.get(LiveSession, scene_id).status == "active"
        if usb_lost:
            assert device_heartbeat(stream)["type"] == "heartbeat_ack"
            assert data(send(client, "GET", path, android))["status"] == "paused"
        else:
            media = f"/devices/media/{waiting.task_id}?task_id={waiting.task_id}"
            assert send(client, "GET", media, device).status_code == 200


@pytest.mark.parametrize(("progress", "reason"), [
    ("playing", "audio_focus_lost"),
    ("accepted", "audio_focus_unavailable"),
    ("expired", "audio_focus_lost"),
])
def test_device_focus_stop_revokes_playback_and_requires_explicit_resume(real_source_client, progress, reason):
    client = real_source_client
    android, device, scene_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{scene_id}"
    room_id = data(send(client, "GET", path, android))["room_id"]
    fallback_faq = send(client, "POST", "/faq", android,
                        {"room_id": room_id, "question": SECOND_QUESTION, "answer": "请平放。"})
    faq_id = data(fallback_faq, 201)["id"]
    data(send(client, "POST", f"/faq/{faq_id}/publish", android, etag=fallback_faq.headers["ETag"]))
    if progress == "playing":
        draft = send(client, "POST", "/narration", android, {"room_id": room_id, "label": "原讲解",
                     "lines": ["欢迎。", "请看商品。"], "interval_seconds": 60})
        narration_id = data(draft, 201)["id"]
        data(send(client, "POST", f"/narration/{narration_id}/publish", android, etag=draft.headers["ETag"]))

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        assert device_heartbeat(stream)["type"] == "heartbeat_ack"
        original = worker.claim_source(sessions)
        assert original and worker.maintain_source(sessions, original, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, original, candidate("before-focus", utc_now()))
        first = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, first, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == first.task_id
        media = f"/devices/media/{first.task_id}?task_id={first.task_id}"
        assert send(client, "GET", media, device).status_code == 200
        stream.send_json(playback_ack(play, 1, "accepted"))
        sequence = 1
        if progress != "accepted":
            sequence = 2
            stream.send_json(playback_ack(play, sequence, "playing"))
        assert device_heartbeat(stream)["type"] == "lease"

        if progress == "playing":
            enabled = data(send(client, "POST", path + "/controls", android,
                                {"action": "narration_on", "expected_generation": original.generation}))
            assert enabled["narration_enabled"]
        worker.record_comment(sessions, original, candidate("queued-at-focus", utc_now(), SECOND_QUESTION))
        waiting = worker.claim_generation(sessions, "reply")
        assert waiting and waiting.task_id != first.task_id
        worker.finish_generation(sessions, waiting, state.runtime_media, audio=sample_audio())

        for invalid in (
            playback_ack(play, sequence, "stopped", reason),
            playback_ack(play, sequence + 1, "stopped", reason, generation=0),
            playback_ack(play, sequence + 1, "stopped", reason, lease_id="incorrect"),
            playback_ack(play, sequence + 1, "stopped", reason, task_id=waiting.task_id),
        ):
            stream.send_json(invalid)
        assert device_heartbeat(stream)["type"] == "lease"
        with sessions() as db:
            assert db.get(PlaybackTask, first.task_id).status == ("accepted" if progress == "accepted" else "playing")
            assert db.get(PlaybackTask, waiting.task_id).dispatched_at is None

        if progress == "playing":
            with sessions.begin() as db:
                task = db.get(PlaybackTask, first.task_id)
                dispatched_device = task.delivery_device_id
                task.delivery_device_id = None
            stream.send_json(playback_ack(play, sequence + 1, "stopped", reason))
            assert device_heartbeat(stream)["type"] == "lease"
            with sessions.begin() as db:
                db.get(PlaybackTask, first.task_id).delivery_device_id = dispatched_device

        if progress == "expired":
            with sessions.begin() as db:
                for task_id in (first.task_id, waiting.task_id):
                    task = db.get(PlaybackTask, task_id)
                    task.status = "expired"
                    task.expires_at = utc_now() - timedelta(milliseconds=1)
            # A pre-dispatch task can expire too, but can never describe a local playback interruption.
            stream.send_json(playback_ack(play, sequence + 1, "stopped", reason, task_id=waiting.task_id))
            assert device_heartbeat(stream)["type"] == "lease"

        focus = playback_ack(play, sequence + 1, "stopped", reason)
        stream.send_json(focus)
        cancel = device_heartbeat(stream)
        assert cancel["type"] == "cancel" and cancel["session_id"] == scene_id
        assert cancel["generation"] == original.generation + 1 and cancel["lease_id"] is None
        assert (cancel["payload"]["status"], cancel["payload"]["status_reason_code"]) == ("paused", reason)
        # A fresh USB heartbeat follows focus loss, but cannot grant a playback lease.
        assert stream.receive_json()["type"] == "heartbeat_ack"
        paused = data(send(client, "GET", path, android))
        assert paused["status"] == "paused" and paused["status_reason_code"] == reason
        assert paused["narration_enabled"] is (progress == "playing")
        assert send(client, "GET", media, device).status_code == 404
        assert not worker.maintain_source(sessions, original, PLATFORM_SESSION_ID)

        expected_terminal = None
        with sessions() as db:
            stopped = db.get(PlaybackTask, first.task_id)
            protected = db.get(PlaybackTask, waiting.task_id)
            assert stopped.status == protected.status == ("expired" if progress == "expired" else "stopped")
            assert protected.dispatched_at is None
            receipt = db.get(PlaybackReceipt, focus["event_id"])
            if progress == "expired":
                assert receipt is None
            else:
                assert receipt is not None and receipt.status == "stopped" and receipt.ack_seq == sequence + 1
                expected_terminal = {"status": "stopped", "received_at": iso(receipt.received_at), "error_code": reason}
        listener_path = f"/reports/sessions/{scene_id}/listener-checks"
        item, = data(send(client, "GET", f"{listener_path}?task_id={first.task_id}", android))["items"]
        assert item["device_terminal_receipt"] == expected_terminal
        admin = admin_token(client)
        evidence_path = f"/admin/analytics/sessions/{scene_id}/tasks/{first.task_id}/evidence"
        assert data(send(client, "GET", evidence_path, admin))["device"]["terminal_receipt"] == expected_terminal

        operations = data(send(client, "GET", "/admin/operations", admin))
        assert operations["summary"]["device_faults"] == 1
        current, = [row for row in operations["sessions"] if row["id"] == scene_id]
        assert current["status_reason_code"] == current["last_fault_code"] == reason
        device_fault, = [alert for alert in operations["alerts"] if alert["code"] == "device_faults"]
        affected, = device_fault["scenes"]
        assert device_fault["count"] == device_fault["scene_count"] == affected["count"] == 1
        assert (affected["id"], affected["status"], affected["last_fault_code"], affected["observed_at"]) == (
            scene_id, "paused", reason, current["last_fault_at"],
        )

        stale = send(client, "POST", path + "/controls", android,
                     {"action": "resume", "expected_generation": original.generation})
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "generation_conflict"
        assert device_heartbeat(stream)["type"] == "heartbeat_ack"
        starting = data(send(client, "POST", path + "/controls", android,
                             {"action": "resume", "expected_generation": paused["generation"]}))
        assert starting["status"] == "starting" and starting["status_reason_code"] is None
        assert stream.receive_json()["payload"]["status"] == "starting"
        assert device_heartbeat(stream)["type"] == "heartbeat_ack"
        recovery = worker.claim_source(sessions)
        assert recovery and worker.maintain_source(sessions, recovery, PLATFORM_SESSION_ID)
        active = stream.receive_json()
        assert active["payload"]["status"] == "active" and active["lease_id"] not in (None, play["lease_id"])
        stream.send_json(focus)
        assert device_heartbeat(stream)["type"] == "lease"
        assert send(client, "GET", media, device).status_code == 404
        worker.record_comment(sessions, recovery, candidate("after-focus-resume", utc_now()))
        current_reply = worker.claim_generation(sessions, "reply")
        worker.finish_generation(sessions, current_reply, state.runtime_media, audio=sample_audio())
        next_play = stream.receive_json()
        assert next_play["type"] == "play" and next_play["task_id"] == current_reply.task_id
        assert next_play["generation"] == original.generation + 2
        with sessions() as db:
            assert db.get(LiveSession, scene_id).status == "active"
            assert db.scalars(select(LiveIncident.code).where(LiveIncident.session_id == scene_id)).all() == [reason]

        error_code = {"playing": "device_busy", "accepted": "private diagnostic text", "expired": {"raw": "omit"}}[progress]
        failed = playback_ack(next_play, 1, "failed", error_code)
        stream.send_json(failed)
        assert device_heartbeat(stream)["type"] == "lease"
        expected_code = "device_busy" if progress == "playing" else None
        with sessions() as db:
            failure = db.get(PlaybackReceipt, failed["event_id"])
            failed_at = iso(failure.received_at)
            assert failure.status == "failed" and failure.error_code == expected_code
        item, = data(send(client, "GET", f"{listener_path}?task_id={current_reply.task_id}", android))["items"]
        assert item["status"] == "failed" and item["device_terminal_receipt"] == {
            "status": "failed", "received_at": failed_at, "error_code": expected_code,
        }
