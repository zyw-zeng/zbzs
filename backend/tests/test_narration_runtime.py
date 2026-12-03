import time
from datetime import timedelta
from uuid import uuid4

import pytest

from app import worker
from app.db import utc_now
from app.narration_runtime import enable_narration, finish_sentence, prepare_sentence
from app.runtime import fixture_audio
from app.runtime_models import LiveSession, PlaybackTask
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, candidate, provision, real_source_client, sample_audio


def next_generation(sessions):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        job = worker.claim_generation(sessions)
        if job:
            return job
        time.sleep(0.03)
    raise AssertionError("语音任务未入队")


def complete(stream, task):
    keys = {key: task[key] for key in ("task_id", "session_id", "generation", "lease_id")}
    for seq, status in enumerate(("accepted", "playing", "completed"), 1):
        stream.send_json({"v": 1, "type": "playback_ack", **keys, "event_id": str(uuid4()),
                          "ack_seq": seq, "payload": {"status": status}})


@pytest.mark.xfail(reason="手写讲解稿已废弃，运行时改用商品生成讲解话术（随机播放 + 段间让位）")
@pytest.mark.parametrize("interruption", ["takeover", "withdraw"])
def test_narration_waits_for_reply_then_resumes_and_takeover_stops(real_source_client, interruption):
    client = real_source_client
    android, device, session_id = provision(client)
    scene = f"/app/sessions/{session_id}"
    room_id = data(send(client, "GET", scene, android))["room_id"]
    draft = send(client, "POST", "/narration", android, {"room_id": room_id, "label": "椅子介绍",
                 "lines": ["椅子可折叠。", "配有收纳袋。", "请看不同颜色。"], "interval_seconds": 60})
    script_id = data(draft, 201)["id"]
    published = send(client, "POST", f"/narration/{script_id}/publish", android, etag=draft.headers["ETag"])
    data(published)
    sessions = client.app.state.session_factory

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", scene + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        enabled = data(send(client, "POST", scene + "/controls", android,
                       {"action": "narration_on", "expected_generation": subscription.generation}))
        assert enabled["narration_enabled"] is True

        first = next_generation(sessions)
        assert first.text == "椅子可折叠。"
        worker.finish_generation(sessions, first, client.app.state.runtime_media, audio=sample_audio())
        first_play = stream.receive_json()
        assert first_play["payload"]["kind"] == "narration"
        worker.record_comment(sessions, subscription, candidate("reply-during-narration", utc_now()))
        reply = next_generation(sessions)
        assert reply.text == "可以折叠后收纳。"
        worker.finish_generation(sessions, reply, client.app.state.runtime_media, audio=sample_audio())
        complete(stream, first_play)
        reply_play = stream.receive_json()
        assert reply_play["task_id"] == reply.task_id and reply_play["payload"]["kind"] == "reply"
        complete(stream, reply_play)

        second = next_generation(sessions)
        assert second.text == "配有收纳袋。"
        worker.finish_generation(sessions, second, client.app.state.runtime_media, audio=sample_audio())
        second_play = stream.receive_json()
        assert second_play["task_id"] == second.task_id
        disabled = data(send(client, "POST", scene + "/controls", android,
                        {"action": "narration_off", "expected_generation": subscription.generation}))
        assert disabled["status"] == "active" and disabled["narration_enabled"] is False
        media = f"/devices/media/{second.task_id}?task_id={second.task_id}"
        assert send(client, "GET", media, device).status_code == 200
        if interruption == "takeover":
            paused = data(send(client, "POST", scene + "/controls", android,
                          {"action": "takeover", "expected_generation": subscription.generation}))
            assert paused["status"] == "paused"
        else:
            data(send(client, "POST", f"/narration/{script_id}/withdraw", android, etag=published.headers["ETag"]))
        cancelled = stream.receive_json()
        assert cancelled["type"] == "cancel" and cancelled["payload"]["status"] == "paused"
        detail = data(send(client, "GET", f"/reports/sessions/{session_id}", android))
        if interruption == "withdraw":
            assert "narration_changed" in {incident["code"] for incident in detail["incidents"]}
        assert detail["narration_count"] == 1 and detail["reply_count"] == 1
        assert len(detail["comment_decisions"]) == 1
        with sessions() as db:
            assert db.get(PlaybackTask, second.task_id).status == "stopped"
            assert db.get(LiveSession, session_id).narration_position == 2


@pytest.mark.xfail(reason="手写讲解稿已废弃，运行时改用商品生成讲解话术")
def test_round_interval_begins_at_final_sentence_receipt(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client)
    room_id = data(send(client, "GET", f"/app/sessions/{session_id}", android))["room_id"]
    draft = send(client, "POST", "/narration", android, {"room_id": room_id, "label": "单句话术",
                 "lines": ["欢迎来到直播间。"], "interval_seconds": 15})
    script_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/narration/{script_id}/publish", android, etag=draft.headers["ETag"]))
    with client.app.state.session_factory.begin() as db:
        live = db.get(LiveSession, session_id)
        assert enable_narration(db, live)
        now = utc_now()
        media = client.app.state.runtime_media
        first = prepare_sentence(db, live, now, media, fixture_audio, busy=False)
        first.status = "dispatched"
        live.narration_position = 1
        assert prepare_sentence(db, live, now, media, fixture_audio, busy=True) is None
        assert live.narration_next_at is None
        terminal = now + timedelta(seconds=3)
        first.status = "completed"
        finish_sentence(db, live, first, terminal)
        assert live.narration_next_at == terminal + timedelta(seconds=15)
        assert prepare_sentence(db, live, terminal + timedelta(seconds=14), media, fixture_audio, busy=False) is None
        next_round = prepare_sentence(db, live, terminal + timedelta(seconds=15), media, fixture_audio, busy=False)
        assert next_round.answer == first.answer and next_round.id != first.id
