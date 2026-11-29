import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import worker
from app.adapters import douyinlive
from app.adapters.douyinlive import DouyinLiveAdapter, RoomProbe, RoomStatus, SourceUnavailable
from app.db import as_utc, utc_now
from app.runtime_models import CommentEvent, DeviceSignal, LiveIncident, LiveSession, PlaybackTask
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, SECOND_QUESTION, candidate, provision, real_source_client, sample_audio


REPLACEMENT = "987654322"


@pytest.fixture
def reader_scene(real_source_client, monkeypatch):
    client = real_source_client
    monkeypatch.setattr(worker, "SOURCE_REVERIFY_INTERVAL", 0.02, raising=False)
    monkeypatch.setattr(worker, "SOURCE_MAINTENANCE_INTERVAL", 0.02, raising=False)

    def prepare(*, mode="shadow"):
        android, _, session_id = provision(client, mode=mode)
        sessions = client.app.state.session_factory
        clock = utc_now()
        if mode == "attended":
            with sessions.begin() as db:
                live = db.get(LiveSession, session_id)
                db.add(DeviceSignal(device_id=live.device_id, workspace_id=live.workspace_id,
                                    connection_id="local-test", seen_at=clock, usb_ready=True))
        path = f"/app/sessions/{session_id}"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        scene = SimpleNamespace(sessions=sessions, id=session_id, now=clock, initial=clock)
        monkeypatch.setattr(worker, "utc_now", lambda: scene.now)
        scene.subscription = worker.claim_source(sessions)
        return scene

    return prepare


def online(scene):
    return RoomStatus("ROOM_ONLINE", "online", ROOM_KEY, scene.now)


def snapshot(scene):
    with scene.sessions() as db:
        live = db.get(LiveSession, scene.id)
        return live.status, live.status_reason_code, live.platform_session_id, (
            as_utc(live.source_expires_at) if live.source_expires_at else None
        )


def run_reader(scene, probe, events):
    return worker.read_source(scene.sessions, SimpleNamespace(probe=probe, events=events), scene.subscription)


async def until(evidence):
    while not evidence():
        await asyncio.sleep(0.005)


def test_silent_rollover_releases_on_worker_expiry_without_device_or_request(reader_scene, real_source_client):
    scene = reader_scene(mode="attended")

    async def drive():
        ready = asyncio.Event()
        confirm_same = asyncio.Event()
        confirm_replacement = asyncio.Event()
        same_committed = asyncio.Event()
        probes = 0

        async def probe(live_id):
            nonlocal probes
            assert live_id == ROOM_KEY
            probes += 1
            if probes == 2:
                await confirm_same.wait()
            elif probes == 3:
                same_committed.set()
                await confirm_replacement.wait()
                return RoomProbe("online", REPLACEMENT, True)
            return RoomProbe("online", PLATFORM_SESSION_ID, True)

        async def events(_live_id, **_timing):
            yield online(scene)
            yield candidate("queued-before-rollover", scene.now)
            ready.set()
            await asyncio.Event().wait()

        reader = asyncio.create_task(run_reader(scene, probe, events))
        try:
            await ready.wait()
            assert snapshot(scene) == ("active", None, PLATFORM_SESSION_ID, scene.now + worker.SOURCE_LEASE)
            scene.now += timedelta(seconds=1)
            confirm_same.set()
            await same_committed.wait()
            assert snapshot(scene) == ("active", None, PLATFORM_SESSION_ID, scene.now + worker.SOURCE_LEASE)
            confirm_replacement.set()
            await reader
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    asyncio.run(asyncio.wait_for(drive(), timeout=2))
    assert snapshot(scene) == ("stopping", "platform_session_changed", PLATFORM_SESSION_ID, None)
    issued_until = scene.initial + worker.SOURCE_LEASE
    with scene.sessions() as db:
        live = db.get(LiveSession, scene.id)
        assert live.generation == scene.subscription.generation + 1
        assert live.lease_id is None and live.stop_confirmation is None and as_utc(live.lease_expires_at) == issued_until
        assert db.scalar(select(PlaybackTask.status).where(PlaybackTask.session_id == scene.id)) == "stopped"
        assert db.scalar(select(LiveIncident.code).where(LiveIncident.session_id == scene.id)) == "platform_session_changed"

    async def expire_in_worker():
        media = real_source_client.app.state.runtime_media
        holder = asyncio.create_task(worker.run_worker(scene.sessions, object(), SimpleNamespace(configured=False), media))
        try:
            scene.now = issued_until
            await until(lambda: snapshot(scene)[0] == "ended")
        finally:
            holder.cancel()
            await asyncio.gather(holder, return_exceptions=True)

    asyncio.run(asyncio.wait_for(expire_in_worker(), timeout=3))
    assert snapshot(scene) == ("ended", "platform_session_changed", PLATFORM_SESSION_ID, None)
    with scene.sessions() as db:
        live = db.get(LiveSession, scene.id)
        assert live.stop_confirmation == "lease_expired" and as_utc(live.ended_at) == issued_until


def test_shadow_rollover_without_playback_lease_ends_immediately(reader_scene):
    scene = reader_scene()
    assert worker.maintain_source(scene.sessions, scene.subscription, PLATFORM_SESSION_ID)
    assert not worker.maintain_source(scene.sessions, scene.subscription, REPLACEMENT)
    assert snapshot(scene) == ("ended", "platform_session_changed", PLATFORM_SESSION_ID, None)


def test_terminal_websocket_status_immediately_cancels_inflight_http(reader_scene):
    scene = reader_scene()

    async def drive():
        probe_pending = asyncio.Event()
        probe_cancelled = asyncio.Event()
        stream_closed = asyncio.Event()
        probes = 0

        async def probe(_live_id):
            nonlocal probes
            probes += 1
            if probes == 1:
                return RoomProbe("online", PLATFORM_SESSION_ID, True)
            probe_pending.set()
            try:
                await asyncio.Event().wait()
            finally:
                probe_cancelled.set()

        async def events(_live_id, **_timing):
            try:
                yield online(scene)
                await probe_pending.wait()
                yield RoomStatus("ROOM_OFFLINE", "offline", ROOM_KEY, scene.now)
            finally:
                stream_closed.set()

        await run_reader(scene, probe, events)
        assert probe_cancelled.is_set() and stream_closed.is_set()

    asyncio.run(asyncio.wait_for(drive(), timeout=2))
    assert snapshot(scene) == ("paused", "source_offline", PLATFORM_SESSION_ID, None)


@pytest.mark.parametrize("send_offline", [False, True])
def test_confirmed_rollover_wins_when_old_socket_finishes_at_the_same_time(reader_scene, send_offline):
    scene = reader_scene()

    async def drive():
        old_stream_waiting = asyncio.Event()
        new_probe_waiting = asyncio.Event()
        switch_platform = asyncio.Event()
        probes = 0

        async def probe(_live_id):
            nonlocal probes
            probes += 1
            if probes == 1:
                return RoomProbe("online", PLATFORM_SESSION_ID, True)
            new_probe_waiting.set()
            await switch_platform.wait()
            return RoomProbe("online", REPLACEMENT, True)

        async def events(_live_id, **_timing):
            yield online(scene)
            old_stream_waiting.set()
            await switch_platform.wait()
            if send_offline:
                yield RoomStatus("ROOM_OFFLINE", "offline", ROOM_KEY, scene.now)

        reader = asyncio.create_task(run_reader(scene, probe, events))
        try:
            await old_stream_waiting.wait()
            await new_probe_waiting.wait()
            switch_platform.set()
            await reader
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    asyncio.run(asyncio.wait_for(drive(), timeout=2))
    assert snapshot(scene) == ("ended", "platform_session_changed", PLATFORM_SESSION_ID, None)


def test_fresh_explicit_platform_mismatch_cancels_playback_before_periodic_http(real_source_client, monkeypatch):
    client = real_source_client
    android, device, scene_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    path = f"/app/sessions/{scene_id}"
    room_id = data(send(client, "GET", path, android))["room_id"]
    draft = send(client, "POST", "/faq", android, {"room_id": room_id, "question": SECOND_QUESTION, "answer": "请平放。"})
    data(send(client, "POST", f"/faq/{data(draft, 201)['id']}/publish", android, etag=draft.headers["ETag"]))
    mismatch = Event()
    stop = Event()
    probes = []
    connections = []
    closed = []

    def probe(request):
        assert request.url.path == f"/api/v1/rooms/{ROOM_KEY}"
        platform_id = PLATFORM_SESSION_ID if not probes else REPLACEMENT
        probes.append(platform_id)
        return httpx.Response(200, json={"ok": True, "data": {"live_id": ROOM_KEY, "room_id": platform_id,
                                                             "status": "online", "is_live": True}})

    class Connection:
        async def __aenter__(self):
            self.first = not connections
            connections.append(self)
            return self

        async def __aexit__(self, *_args):
            closed.append(self)

        async def __aiter__(self):
            yield json.dumps({"type": "system", "event": "live_status", "code": "ROOM_ONLINE", "room_id": ROOM_KEY})
            if self.first and await asyncio.to_thread(mismatch.wait, 5):
                yield json.dumps({"method": "WebcastChatMessage", "content": "other-platform-chat",
                                  "common": {"roomId": REPLACEMENT, "msgId": "1001",
                                             "createTime": int(utc_now().timestamp() * 1000)}})
            await asyncio.to_thread(stop.wait, 5)

    monkeypatch.setattr(douyinlive, "connect", lambda *_args, **_kwargs: Connection())
    adapter = DouyinLiveAdapter("http://127.0.0.1:9", "ws://127.0.0.1:9", "test-only-source-key",
                                timestamp_unit="milliseconds", http_transport=httpx.MockTransport(probe))

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        first = worker.claim_source(sessions)
        with ThreadPoolExecutor(max_workers=1) as executor:
            reading = executor.submit(lambda: asyncio.run(worker.read_source(sessions, adapter, first)))
            try:
                assert stream.receive_json()["payload"]["status"] == "active"
                worker.record_comment(sessions, first, candidate("prior-comment", utc_now()))
                original = worker.claim_generation(sessions, "reply")
                worker.finish_generation(sessions, original, state.runtime_media, audio=sample_audio())
                play = stream.receive_json()
                assert play["type"] == "play" and play["task_id"] == original.task_id
                media = f"/devices/media/{original.task_id}?task_id={original.task_id}"
                assert send(client, "GET", media, device).status_code == 200
                worker.record_comment(sessions, first, candidate("waiting-comment", utc_now(), SECOND_QUESTION))

                mismatch.set()
                reading.result(timeout=3)
                cancelled = stream.receive_json()
                assert cancelled["type"] == "cancel" and cancelled["lease_id"] is None
                assert cancelled["payload"]["status"] == "paused" and cancelled["payload"]["status_reason_code"] == "source_unknown"
                assert cancelled["generation"] == first.generation + 1
                assert send(client, "GET", media, device).status_code == 404
                assert probes == [PLATFORM_SESSION_ID] and closed == connections
                with sessions() as db:
                    assert db.get(LiveSession, scene_id).platform_session_id == PLATFORM_SESSION_ID
                    assert db.scalars(select(PlaybackTask.status).where(PlaybackTask.session_id == scene_id)).all() == ["stopped", "stopped"]
                    assert "other-platform-chat" not in db.scalars(select(CommentEvent.text).where(CommentEvent.session_id == scene_id)).all()
            finally:
                stop.set()

        stream.send_json({"v": 1, "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["type"] == "heartbeat_ack"
        data(send(client, "POST", path + "/controls", android,
                  {"action": "resume", "expected_generation": cancelled["generation"]}))
        assert stream.receive_json()["payload"]["status"] == "starting"
        new = worker.claim_source(sessions)
        asyncio.run(worker.read_source(sessions, adapter, new))
        stopping = data(send(client, "GET", path, android))
        assert stopping["status"] == "stopping" and stopping["stop_confirmation"] is None
        assert stopping["status_reason_code"] == "platform_session_changed" and stopping["platform_session_id"] == PLATFORM_SESSION_ID
        stop_frame = stream.receive_json()
        assert stop_frame["payload"]["status"] == "stopping" and stop_frame["lease_id"] is None
        stream.send_json({"v": 1, "type": "stop_ack", "session_id": scene_id, "generation": stop_frame["generation"]})
        assert stream.receive_json()["payload"]["status"] == "ended"
        ended = data(send(client, "GET", path, android))
        assert ended["status"] == "ended" and ended["status_reason_code"] == "platform_session_changed"
        assert ended["stop_confirmation"] == "device_ack"
        assert probes == [PLATFORM_SESSION_ID, REPLACEMENT] and closed == connections
        assert send(client, "GET", media, device).status_code == 404


def test_rejected_initial_http_authorization_does_not_start_websocket(reader_scene, monkeypatch):
    scene = reader_scene()
    requests = []

    def unauthorized(request):
        requests.append(request.url.path)
        return httpx.Response(401)

    def websocket(*_args, **_kwargs):
        pytest.fail("WebSocket opened without authorized HTTP confirmation")

    monkeypatch.setattr(douyinlive, "connect", websocket)
    adapter = DouyinLiveAdapter("http://127.0.0.1:9", "ws://127.0.0.1:9", "test-only-source-key",
                                timestamp_unit="milliseconds", http_transport=httpx.MockTransport(unauthorized))
    asyncio.run(worker.read_source(scene.sessions, adapter, scene.subscription))
    assert requests == [f"/api/v1/rooms/{ROOM_KEY}"]
    assert snapshot(scene) == ("paused", "source_unavailable", None, None)


def test_first_reverification_is_due_from_http_completion_even_if_online_frame_waits(reader_scene, monkeypatch):
    scene = reader_scene()
    monotonic = 100.0
    probe_times = []
    clocked_loop = SimpleNamespace(time=lambda: monotonic)
    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(
        get_running_loop=lambda: clocked_loop, create_task=asyncio.create_task, wait=asyncio.wait, gather=asyncio.gather,
    ))

    async def probe(_live_id):
        probe_times.append(monotonic)
        if len(probe_times) == 1:
            return RoomProbe("online", PLATFORM_SESSION_ID, True)
        return RoomProbe("offline", None, False)

    async def events(_live_id, **_timing):
        nonlocal monotonic
        monotonic = 101.0
        yield online(scene)
        await asyncio.Event().wait()

    asyncio.run(asyncio.wait_for(run_reader(scene, probe, events), timeout=2))
    assert probe_times == [100.0, 101.0]
    assert snapshot(scene)[:3] == ("paused", "source_offline", PLATFORM_SESSION_ID)


def test_inflight_http_and_repeated_online_frames_cannot_extend_evidence_deadline(reader_scene):
    scene = reader_scene()
    deadline = scene.initial + timedelta(seconds=35)

    async def drive():
        probe_pending = asyncio.Event()
        probe_late = asyncio.Event()
        frames = asyncio.Queue()
        probes = 0

        async def probe(_live_id):
            nonlocal probes
            probes += 1
            if probes != 1:
                probe_pending.set()
                await probe_late.wait()
            return RoomProbe("online", PLATFORM_SESSION_ID, True)

        async def events(_live_id, **_timing):
            yield online(scene)
            while True:
                yield await frames.get()

        reader = asyncio.create_task(run_reader(scene, probe, events))
        try:
            await probe_pending.wait()
            for seconds in (*range(4, 33, 4), 34):
                scene.now = scene.initial + timedelta(seconds=seconds)
                frames.put_nowait(online(scene))
                await until(lambda: snapshot(scene)[3] == min(scene.now + worker.SOURCE_LEASE, deadline))
            scene.now = deadline
            probe_late.set()
            await reader
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        assert probes == 2

    asyncio.run(asyncio.wait_for(drive(), timeout=2))
    assert snapshot(scene) == ("paused", "source_lease_expired", PLATFORM_SESSION_ID, None)


@pytest.mark.parametrize("outcome", ["unknown", "offline", "unavailable"])
def test_unsuccessful_periodic_probe_uses_existing_pause_reason(reader_scene, outcome):
    scene = reader_scene()
    probes = 0

    async def probe(_live_id):
        nonlocal probes
        probes += 1
        if probes == 1:
            return RoomProbe("online", PLATFORM_SESSION_ID, True)
        if outcome == "unavailable":
            raise SourceUnavailable("synthetic probe failure")
        return RoomProbe(outcome, None, False)

    async def events(_live_id, **_timing):
        yield online(scene)
        await asyncio.Event().wait()

    asyncio.run(asyncio.wait_for(run_reader(scene, probe, events), timeout=2))
    assert snapshot(scene) == ("paused", f"source_{outcome}", PLATFORM_SESSION_ID, None)
