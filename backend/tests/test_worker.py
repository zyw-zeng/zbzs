import asyncio
import hashlib
import io
import wave
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import worker
from app.adapters.douyinlive import CommentCandidate, RoomProbe, RoomStatus
from app.adapters.minimax import AudioResult
from app.config import Settings
from app.db import utc_now
from app.main import create_app
from app.runtime_models import CommentEvent, LiveIncident, LiveSession, PlaybackTask
from test_runtime import PREFIX, data, login, send


ROOM_KEY = "123456789"
PLATFORM_SESSION_ID = "987654321"
QUESTION = "可以折叠吗"
APPROVED_ANSWER = "可以折叠后收纳。"


def sample_audio():
    audio = io.BytesIO()
    with wave.open(audio, "wb") as output:
        output.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        output.writeframes(b"\x01\x00" * 480)
    return AudioResult(audio.getvalue(), 20)


@pytest.fixture
def real_source_client(tmp_path, monkeypatch):
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("ZBZS_DOUYINLIVE_HTTP_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_WS_URL", "ws://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_API_KEY", "test-only-source-key")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_TIMESTAMP_UNIT", "seconds")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_TIMESTAMP_FIELD", "common.createTime")
    settings = Settings(
        dev_mode=True, demo_grants=True, fixture_source=False, demo_room_key=ROOM_KEY,
        database_url="sqlite+pysqlite:///" + (tmp_path / "worker.sqlite3").as_posix(),
        signing_key="local-worker-test-signing-key-only",
        bootstrap_admin_username="platform-admin", bootstrap_admin_password="local-worker-admin-only",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def provision(client, *, mode="attended"):
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    account = data(send(client, "POST", "/admin/users", admin, {
        "username": "worker-merchant", "workspace_name": "评论联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, account["username"], account["initial_password"], "web")
    android = login(client, account["username"], account["initial_password"], "android")
    room = data(send(client, "POST", "/rooms", web, {"room_key": ROOM_KEY, "label": "测试房间"}), 201)
    draft = send(client, "POST", "/faq", web, {"room_id": room["id"], "question": QUESTION, "answer": APPROVED_ANSWER})
    faq = data(draft, 201)
    data(send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"]))
    installation = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "测试 Android",
    }), 201)
    device = data(send(client, "POST", f"/app/installations/{installation['id']}/token", android))["device_token"]
    created = data(send(client, "POST", "/app/sessions", android, {
        "room_id": room["id"], "device_id": installation["id"], "mode": mode,
    }), 201)
    return android, device, created["id"]


def candidate(message_id, source_at, text=QUESTION):
    # Assert the worker validates the timestamp even if the adapter reports freshness.
    return CommentCandidate(text, message_id, source_at, utc_now(), PLATFORM_SESSION_ID, True)


@pytest.mark.parametrize("ending", ["stop", "usb_loss"])
def test_real_source_worker_gates_and_cancels_playback(real_source_client, ending):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{session_id}"
    audio = sample_audio()

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        starting = data(send(client, "POST", path + "/controls", android, {
            "action": "start", "expected_generation": 0,
        }), 202)
        assert starting["source"] == "douyinlive"
        assert starting["status"] == "starting"
        assert stream.receive_json()["payload"]["status"] == "starting"

        subscription = worker.claim_source(sessions)
        assert subscription is not None and subscription.live_id == ROOM_KEY
        assert worker.claim_source(sessions) is None
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        active = stream.receive_json()
        assert active["type"] == "sync"
        assert active["payload"]["status"] == "active" and active["lease_id"]

        worker.record_comment(sessions, subscription, candidate("missing-time", None))
        worker.record_comment(sessions, subscription, candidate("stale", utc_now() - timedelta(seconds=30)))
        fresh = candidate("fresh", utc_now())
        worker.record_comment(sessions, subscription, fresh)
        worker.record_comment(sessions, subscription, fresh)
        with sessions() as db:
            comments = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id)).all()
            assert {event.source_message_id: event.decision for event in comments} == {
                "missing-time": "shadow", "stale": "shadow", "fresh": "queued",
            }
            assert len(comments) == 3
            task = db.scalars(select(PlaybackTask).where(PlaybackTask.session_id == session_id)).one()
            assert task.status == "queued"
            task_id = task.id

        generation = worker.claim_generation(sessions)
        assert generation.task_id == task_id
        assert generation.text == APPROVED_ANSWER
        assert generation.provider_voice_id == "female-shaonv"
        worker.finish_generation(sessions, generation, state.runtime_media, audio=audio)
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == task_id
        assert play["payload"]["sha256"] == hashlib.sha256(audio.wav).hexdigest()
        assert play["payload"]["duration_ms"] == audio.duration_ms
        media_path = f"/devices/media/{task_id}?task_id={task_id}"
        downloaded = send(client, "GET", media_path, device)
        assert downloaded.status_code == 200 and downloaded.content == audio.wav

        worker.record_comment(sessions, subscription, candidate("second", utc_now()))
        late = worker.claim_generation(sessions)
        assert late is not None and late.task_id != task_id
        if ending == "stop":
            stopped = data(send(client, "POST", path + "/controls", android, {
                "action": "stop", "expected_generation": play["generation"],
            }), 202)
            assert stopped["status"] == "stopping"
            expected = "stopping"
        else:
            stream.send_json({"v": 1, "type": "route_status", "payload": {"usb_ready": False}})
            expected = "paused"
        cancel = stream.receive_json()
        assert cancel["type"] == "cancel"
        assert cancel["payload"]["status"] == expected
        assert cancel["generation"] > play["generation"] and cancel["lease_id"] is None
        assert send(client, "GET", media_path, device).status_code == 404

        assert not worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        worker.finish_generation(sessions, late, state.runtime_media, audio=audio)
        with sessions() as db:
            assert db.get(PlaybackTask, task_id).status == "stopped"
            assert db.get(PlaybackTask, late.task_id).status == "stopped"
        assert not (state.runtime_media / f"{late.task_id}.wav").exists()

        if ending == "stop":
            stream.send_json({"v": 1, "type": "stop_ack", "session_id": session_id, "generation": cancel["generation"]})
            assert stream.receive_json()["payload"]["status"] == "ended"
            assert data(send(client, "GET", path, android))["stop_confirmation"] == "device_ack"


def test_source_reader_processes_online_comment_then_offline(real_source_client):
    client = real_source_client
    android, _, session_id = provision(client, mode="shadow")
    path = f"/app/sessions/{session_id}"
    starting = data(send(client, "POST", path + "/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    assert starting["status"] == "starting" and starting["source"] == "douyinlive"
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription is not None
    stream_closed = False

    async def probe(live_id):
        assert live_id == ROOM_KEY
        return RoomProbe("online", PLATFORM_SESSION_ID, True)

    async def events(live_id, *, confirmed_platform_session_id, freshness_since):
        nonlocal stream_closed
        assert live_id == ROOM_KEY and confirmed_platform_session_id == PLATFORM_SESSION_ID
        assert freshness_since <= utc_now()
        try:
            yield RoomStatus("ROOM_ONLINE", "online", ROOM_KEY, utc_now())
            yield candidate("reader-comment", utc_now())
            yield RoomStatus("ROOM_OFFLINE", "offline", ROOM_KEY, utc_now())
            pytest.fail("Reader continued after the offline event")
        finally:
            stream_closed = True

    adapter = SimpleNamespace(probe=probe, events=events)

    async def read():
        await asyncio.wait_for(worker.read_source(sessions, adapter, subscription), timeout=3)

    asyncio.run(read())
    assert stream_closed
    comments = data(send(client, "GET", path + "/comments?limit=10", android))["items"]
    assert len(comments) == 1
    assert comments[0]["text"] == QUESTION and comments[0]["decision"] == "shadow"
    assert comments[0]["received_at"].endswith("+00:00")
    with sessions() as db:
        row = db.get(LiveSession, session_id)
        assert row.platform_session_id == PLATFORM_SESSION_ID and row.started_at is not None
        assert row.status == "paused" and row.source_owner is None and row.lease_id is None
        event = db.scalars(select(CommentEvent).where(CommentEvent.session_id == session_id)).one()
        assert (event.source_message_id, event.text, event.decision) == ("reader-comment", QUESTION, "shadow")
        incident = db.scalars(select(LiveIncident).where(LiveIncident.session_id == session_id)).one()
        assert incident.code == "source_offline"
        assert db.scalar(select(PlaybackTask).where(PlaybackTask.session_id == session_id)) is None
