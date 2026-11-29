from uuid import uuid4

from sqlalchemy import func, select

from app import worker
from app.db import utc_now
from app.models import WorkspaceSettings
from app.runtime_models import LiveIncident, LiveSession, PlaybackReceipt, PlaybackTask
from test_runtime import PREFIX, data, login, send
from test_worker import PLATFORM_SESSION_ID, SECOND_QUESTION, candidate, provision, real_source_client, sample_audio


def test_disabling_previous_voice_cancels_playing_and_inflight_audio(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    user_id = data(send(client, "GET", "/me", android))["id"]
    path = f"/app/sessions/{session_id}"
    voices_path = f"/admin/users/{user_id}/voice-profiles"
    first_voice, = data(send(client, "GET", voices_path, admin))["items"]
    second_voice = data(send(client, "POST", voices_path, admin, {
        "provider_voice_id": "second-local-test", "label": "备用音色",
    }), 201)
    room_id = data(send(client, "GET", path, android))["room_id"]
    draft = send(client, "POST", "/faq", android, {"room_id": room_id, "question": SECOND_QUESTION, "answer": "请平放。"})
    faq_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/faq/{faq_id}/publish", android, etag=draft.headers["ETag"]))
    state = client.app.state
    sessions = state.session_factory
    usb = {"usb_ready": True, "route": "USB"}

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": usb})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = stream.receive_json()
        assert active["payload"]["status"] == "active"

        worker.record_comment(sessions, subscription, candidate("voice-play", utc_now()))
        first = worker.claim_generation(sessions)
        worker.finish_generation(sessions, first, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == first.task_id
        media_path = f"/devices/media/{first.task_id}?task_id={first.task_id}"
        assert send(client, "GET", media_path, device).status_code == 200

        ack_fields = {field: play[field] for field in ("task_id", "session_id", "generation", "lease_id")}
        for seq, status in enumerate(("accepted", "playing"), 1):
            stream.send_json({"v": 1, "type": "playback_ack", "event_id": str(uuid4()), "ack_seq": seq,
                              **ack_fields, "payload": {"status": status}})
        stream.send_json({"v": 1, "type": "heartbeat", "payload": usb})
        assert stream.receive_json()["type"] == "lease"

        worker.record_comment(sessions, subscription, candidate("voice-late", utc_now(), text=SECOND_QUESTION))
        in_flight = worker.claim_generation(sessions)
        assert in_flight and in_flight.task_id != first.task_id
        workspace = send(client, "GET", "/settings", android)
        data(send(client, "PATCH", "/settings", android, {"voice_profile_id": second_voice["id"]},
                  etag=workspace.headers["ETag"]))

        disabled = data(send(client, "PATCH", f"{voices_path}/{first_voice['id']}", admin,
                             {"enabled": False, "reason": "停止已撤销的音色"}, etag=first_voice["etag"]))
        assert disabled["enabled"] is False and disabled["is_default"] is False
        assert data(send(client, "GET", "/settings", android))["voice_profile_id"] == second_voice["id"]
        cancelled = stream.receive_json()
        assert (cancelled["type"], cancelled["generation"], cancelled["lease_id"]) == ("cancel", active["generation"] + 1, None)
        assert cancelled["payload"]["status"] == "paused"
        assert cancelled["payload"]["status_reason_code"] == "voice_disabled"
        assert send(client, "GET", media_path, device).status_code == 404

        data(send(client, "PATCH", f"{voices_path}/{first_voice['id']}", admin,
                  {"enabled": True, "reason": "重新获得音色授权"}, etag=disabled["etag"]))
        worker.finish_generation(sessions, in_flight, state.runtime_media, audio=sample_audio())
        assert not (state.runtime_media / f"{in_flight.task_id}.wav").exists()
        stream.send_json({"v": 1, "type": "playback_ack", "event_id": str(uuid4()), "ack_seq": 3,
                          **ack_fields, "payload": {"status": "completed"}})
        stream.send_json({"v": 1, "type": "heartbeat", "payload": usb})
        assert stream.receive_json()["type"] == "heartbeat_ack"
        with sessions() as db:
            row = db.get(LiveSession, session_id)
            assert (row.status, row.status_reason_code, row.lease_id) == ("paused", "voice_disabled", None)
            assert all(db.get(PlaybackTask, task).status == "stopped" for task in (first.task_id, in_flight.task_id))
            assert db.scalar(select(func.count()).select_from(PlaybackReceipt).where(
                PlaybackReceipt.task_id == first.task_id, PlaybackReceipt.status == "completed",
            )) == 0
            assert db.scalar(select(func.count()).select_from(LiveIncident).where(
                LiveIncident.session_id == session_id, LiveIncident.code == "voice_disabled",
            )) == 1

        resumed = data(send(client, "POST", path + "/controls", android, {
            "action": "resume", "expected_generation": cancelled["generation"],
        }))
        assert resumed["status"] == "starting" and resumed["status_reason_code"] is None
        assert stream.receive_json()["payload"]["status"] == "starting"
        new_subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, new_subscription, PLATFORM_SESSION_ID)
        fresh_lease = stream.receive_json()
        assert fresh_lease["lease_id"] and fresh_lease["lease_id"] != active["lease_id"]
        worker.record_comment(sessions, new_subscription, candidate("voice-replacement", utc_now()))
        replacement = worker.claim_generation(sessions)
        assert replacement and replacement.provider_voice_id == "second-local-test"


def test_real_attended_start_requires_enabled_default_voice(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    path = f"/app/sessions/{session_id}"
    with client.app.state.session_factory.begin() as db:
        workspace_id = db.get(LiveSession, session_id).workspace_id
        db.get(WorkspaceSettings, workspace_id).voice_profile_id = None

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        denied = send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0})
        assert denied.status_code == 409 and denied.json()["error"]["code"] == "voice_unavailable"
        still_draft = data(send(client, "GET", path, android))
        assert (still_draft["status"], still_draft["generation"]) == ("ready", 0)
        shadow = data(send(client, "POST", "/app/sessions", android, {
            "room_id": still_draft["room_id"], "device_id": still_draft["device_id"], "mode": "shadow",
        }), 201)
        started = data(send(client, "POST", f"/app/sessions/{shadow['id']}/controls", android, {
            "action": "start", "expected_generation": 0,
        }), 202)
        assert started["status"] == "starting" and started["mode"] == "shadow"
