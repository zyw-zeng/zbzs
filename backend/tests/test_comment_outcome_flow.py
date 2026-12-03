from app import worker
from app.db import utc_now
from test_audio_focus_interruptions import device_heartbeat, playback_ack
from test_operations import admin_token
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, SECOND_QUESTION, candidate, provision, real_source_client, sample_audio


def test_comment_outcomes_follow_device_completion_and_failure_on_existing_surfaces(real_source_client):
    client = real_source_client
    state = client.app.state
    admin = admin_token(client)
    android, device, scene_id = provision(client)
    path = f"/app/sessions/{scene_id}"
    room = data(send(client, "GET", path, android))["room_id"]
    second = send(client, "POST", "/faq", android, {"room_id": room, "question": SECOND_QUESTION, "answer": "请平放。"})
    data(send(client, "POST", f"/faq/{data(second, 201)['id']}/publish", android, etag=second.headers["ETag"]))

    def assert_outcomes(**updates):
        expected = {
            "source": "douyinlive", "received": 5, "played": 0, "pending": 2,
            "unplayed": 0, "protected": 1, "unmatched": 1, "fallback": 0, "ignored": 1,
            **updates,
        }
        diagnostics = data(send(client, "GET", path + "/diagnostics", android))
        merchant = data(send(client, "GET", f"/reports/dashboard?room_id={room}&source=douyinlive", android))
        platform = data(send(client, "GET", "/admin/analytics/dashboard?source=douyinlive", admin))
        detail = data(send(client, "GET", f"/admin/analytics/sessions/{scene_id}", admin))
        for snapshot in (diagnostics, merchant, platform, detail["pipeline"]):
            assert snapshot["comment_outcomes"] == {"items": [expected]}
        assert merchant["summary"]["reply_count"] == expected["played"]

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(state.session_factory)
        assert subscription and worker.maintain_source(state.session_factory, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"

        first = candidate("outcomes-first", utc_now())
        for event in (
            first, first, candidate("outcomes-second", utc_now(), SECOND_QUESTION),
            candidate("outcomes-protected", utc_now(), "我要投诉"),
            candidate("outcomes-unmatched", utc_now(), "请问有粉色系列吗"),
            candidate("outcomes-unverified", None),
        ):
            worker.record_comment(state.session_factory, subscription, event)
        assert_outcomes()

        assert worker.maintain_source(state.session_factory, subscription, PLATFORM_SESSION_ID)
        generation = worker.claim_generation(state.session_factory, "reply")
        worker.finish_generation(state.session_factory, generation, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == generation.task_id
        for seq, status in enumerate(("accepted", "playing", "completed"), 1):
            stream.send_json(playback_ack(play, seq, status))
        assert device_heartbeat(stream)["type"] == "lease"
        assert_outcomes(played=1, pending=1)

        assert worker.maintain_source(state.session_factory, subscription, PLATFORM_SESSION_ID)
        other = worker.claim_generation(state.session_factory, "reply")
        worker.finish_generation(state.session_factory, other, state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == other.task_id
        stream.send_json(playback_ack(play, 1, "failed"))
        assert device_heartbeat(stream)["type"] == "lease"
        assert_outcomes(played=1, pending=0, unplayed=1)
