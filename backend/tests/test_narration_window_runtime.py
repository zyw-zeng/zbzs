from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app import narration_runtime, runtime_stream, worker
from app.db import utc_now
from app.runtime import fixture_audio
from app.runtime_models import LiveSession, PlaybackTask
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, candidate, provision, real_source_client, sample_audio


@pytest.mark.xfail(reason="手写讲解稿已废弃，每日时段随运行时迁移，本测试待改写")
@pytest.mark.parametrize(("window", "opens", "closes"), [
    ({"start": "09:00", "end": "10:00"}, datetime(2030, 1, 2, 1, tzinfo=UTC), datetime(2030, 1, 2, 2, tzinfo=UTC)),
    ({"start": "23:00", "end": "01:00"}, datetime(2030, 1, 2, 15, tzinfo=UTC), datetime(2030, 1, 2, 17, tzinfo=UTC)),
])
def test_narration_windows_limit_task_lifetime_and_preserve_scene_progress(real_source_client, monkeypatch, window, opens, closes):
    client = real_source_client
    _, _, session_id = provision(client)
    version = SimpleNamespace(id="published-version", script_id="published-script", lines=["第一句。", "第二句。"],
                              interval_seconds=30, playback_window=window)
    monkeypatch.setattr(narration_runtime, "published_script", lambda _db, _row: (version, opens))
    media = client.app.state.runtime_media
    with client.app.state.session_factory.begin() as db:
        scene = db.get(LiveSession, session_id)
        assert narration_runtime.enable_narration(db, scene)
        prepare = narration_runtime.prepare_sentence
        assert prepare(db, scene, opens - timedelta(milliseconds=1), media, fixture_audio, busy=False) is None
        assert scene.narration_enabled and scene.narration_position == 0

        first = prepare(db, scene, opens, media, fixture_audio, busy=False)
        assert first.answer == "第一句。" and first.expires_at == opens + timedelta(seconds=20)
        first.status = "completed"
        scene.narration_position = 1

        near_end = closes - timedelta(seconds=3)
        second = prepare(db, scene, near_end, media, fixture_audio, busy=True)
        assert second.answer == "第二句。" and second.expires_at == closes
        second.status = "ready"
        second.duration_ms = 2900

        class DispatchClock(datetime):
            @classmethod
            def now(cls, tz):
                return near_end.astimezone(tz)

        monkeypatch.setattr(runtime_stream, "datetime", DispatchClock)
        assert runtime_stream.next_play(db, scene, SimpleNamespace(send_sequence=0), near_end, media) is None
        assert second.status == "expired"
        assert prepare(db, scene, closes, media, fixture_audio, busy=False) is None
        assert scene.narration_enabled and scene.narration_position == 1 and scene.narration_next_at is None
        resumed = prepare(db, scene, opens + timedelta(days=1), media, fixture_audio, busy=False)
        assert resumed.answer == second.answer and resumed.id != second.id


def test_interactive_replies_continue_while_published_narration_window_is_closed(real_source_client):
    client = real_source_client
    android, device, session_id = provision(client)
    path = f"/app/sessions/{session_id}"
    room_id = data(send(client, "GET", path, android))["room_id"]
    local = utc_now().astimezone(ZoneInfo("Asia/Shanghai"))
    window = {"start": (local + timedelta(hours=2)).strftime("%H:%M"), "end": (local + timedelta(hours=3)).strftime("%H:%M")}
    draft = send(client, "POST", "/narration", android, {
        "room_id": room_id, "label": "定时讲解", "lines": ["欢迎来到直播间。"], "interval_seconds": 0,
        "playback_window": window,
    })
    script_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/narration/{script_id}/publish", android, etag=draft.headers["ETag"]))
    sessions = client.app.state.session_factory

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        scene = data(send(client, "POST", path + "/controls", android,
                          {"action": "narration_on", "expected_generation": subscription.generation}))
        assert scene["narration_enabled"]

        worker.record_comment(sessions, subscription, candidate("reply-outside-narration-window", utc_now()))
        job = worker.claim_generation(sessions, "reply")
        assert job is not None
        worker.finish_generation(sessions, job, client.app.state.runtime_media, audio=sample_audio())
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == job.task_id and play["payload"]["kind"] == "reply"
        assert worker.claim_generation(sessions, "narration") is None
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(PlaybackTask).where(PlaybackTask.kind == "narration")) == 0
            assert db.get(LiveSession, session_id).narration_enabled
