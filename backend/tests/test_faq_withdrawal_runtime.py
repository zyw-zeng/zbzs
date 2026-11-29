from uuid import uuid4

from sqlalchemy import select

from app import worker
from app.db import utc_now
from app.narration_runtime import current_task_content
from app.runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackTask
from test_runtime import PREFIX, data, send
from test_worker import APPROVED_ANSWER, PLATFORM_SESSION_ID, candidate, provision, real_source_client, sample_audio


def faq_for_session(client, token, session_path):
    room_id = data(send(client, "GET", session_path, token))["room_id"]
    faq, = data(send(client, "GET", f"/faq?room_id={room_id}", token))["items"]
    path = f"/faq/{faq['id']}"
    response = send(client, "GET", path, token)
    data(response)
    return path, response


def test_faq_epochs_preserve_normal_replacement_and_fence_late_generation(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client)
    session_path = f"/app/sessions/{session_id}"
    faq_path, original = faq_for_session(client, android, session_path)
    original_revision = data(original)["published_revision"]
    sessions = client.app.state.session_factory
    media = client.app.state.runtime_media
    with sessions.begin() as db:
        scene = db.get(LiveSession, session_id)
        db.add(DeviceSignal(device_id=scene.device_id, workspace_id=scene.workspace_id,
                            connection_id=str(uuid4()), seen_at=utc_now(), usb_ready=True))

    data(send(client, "POST", session_path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    worker.record_comment(sessions, subscription, candidate("legacy-epoch", utc_now()))
    old_job = worker.claim_generation(sessions)
    assert old_job.text == APPROVED_ANSWER
    with sessions.begin() as db:
        task = db.get(PlaybackTask, old_job.task_id)
        event = db.get(CommentEvent, task.comment_id)
        assert event.evidence == {"type": "faq", "id": data(original)["id"],
                                  "revision": original_revision, "publication_epoch": 0}
        event.evidence = {key: value for key, value in event.evidence.items() if key != "publication_epoch"}

    changed = send(client, "PATCH", faq_path, android, {"answer": "新版答复仍允许折叠。"}, etag=original.headers["ETag"])
    data(changed)
    published = send(client, "POST", faq_path + "/publish", android, etag=changed.headers["ETag"])
    revision = data(published)["published_revision"]
    assert revision != original_revision
    worker.finish_generation(sessions, old_job, media, audio=sample_audio())
    with sessions() as db:
        scene = db.get(LiveSession, session_id)
        task = db.get(PlaybackTask, old_job.task_id)
        assert task.status == "ready" and current_task_content(db, scene, task, utc_now())

    worker.record_comment(sessions, subscription, candidate("late-after-withdrawal", utc_now()))
    late_job = worker.claim_generation(sessions)
    assert late_job.text == "新版答复仍允许折叠。"
    withdrawn = send(client, "POST", faq_path + "/withdraw", android, etag=published.headers["ETag"])
    assert data(withdrawn)["published_revision"] is None
    worker.record_comment(sessions, subscription, candidate("while-withdrawn", utc_now()))
    assert worker.claim_generation(sessions) is None

    republished = send(client, "POST", faq_path + "/publish", android, etag=withdrawn.headers["ETag"])
    assert data(republished)["published_revision"] == revision
    worker.finish_generation(sessions, late_job, media, audio=sample_audio())
    with sessions() as db:
        assert db.get(PlaybackTask, late_job.task_id).status == "stopped"
        scene = db.get(LiveSession, session_id)
        assert not current_task_content(db, scene, db.get(PlaybackTask, old_job.task_id), utc_now())
    assert not (media / f"{late_job.task_id}.wav").exists()

    worker.record_comment(sessions, subscription, candidate("after-republish", utc_now()))
    new_job = worker.claim_generation(sessions)
    assert new_job.text == late_job.text
    with sessions() as db:
        task = db.get(PlaybackTask, new_job.task_id)
        assert db.get(CommentEvent, task.comment_id).evidence["publication_epoch"] == 1


def test_withdrawn_faq_cancels_playing_audio_and_records_specific_incident(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    session_path = f"/app/sessions/{session_id}"
    faq_path, published = faq_for_session(client, android, session_path)
    sessions = client.app.state.session_factory

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", session_path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, subscription, candidate("faq-playing", utc_now()))
        job = worker.claim_generation(sessions)
        worker.finish_generation(sessions, job, client.app.state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == job.task_id
        media_path = f"/devices/media/{job.task_id}?task_id={job.task_id}"
        assert send(client, "GET", media_path, device).status_code == 200
        identity = {key: play[key] for key in ("session_id", "task_id", "generation", "lease_id")}
        for seq, status in enumerate(("accepted", "playing"), 1):
            stream.send_json({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                              "ack_seq": seq, "payload": {"status": status}})
        stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["type"] == "lease"
        with sessions() as db:
            assert db.get(PlaybackTask, job.task_id).status == "playing"

        data(send(client, "POST", faq_path + "/withdraw", android, etag=published.headers["ETag"]))
        stopped = stream.receive_json()
        assert stopped["type"] == "cancel" and stopped["payload"]["status"] == "paused"
        assert stopped["generation"] > play["generation"] and stopped["lease_id"] is None
        assert send(client, "GET", media_path, device).status_code == 404
        with sessions() as db:
            assert db.get(PlaybackTask, job.task_id).status == "stopped"
            assert db.scalar(select(LiveIncident.code).where(LiveIncident.session_id == session_id)) == "faq_withdrawn"
