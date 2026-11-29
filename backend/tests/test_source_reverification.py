import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import worker
from app.adapters.douyinlive import RoomProbe, RoomStatus, SourceUnavailable
from app.db import as_utc, utc_now
from app.runtime_models import DeviceSignal, LiveIncident, LiveSession, PlaybackTask
from test_runtime import data, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, candidate, provision, real_source_client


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


def test_quiet_room_gets_same_id_proof_then_silent_rollover_ends_old_work(reader_scene):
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
    assert snapshot(scene) == ("ended", "platform_session_changed", PLATFORM_SESSION_ID, None)
    with scene.sessions() as db:
        assert db.get(LiveSession, scene.id).generation == scene.subscription.generation + 1
        assert db.scalar(select(PlaybackTask.status).where(PlaybackTask.session_id == scene.id)) == "stopped"
        assert db.scalar(select(LiveIncident.code).where(LiveIncident.session_id == scene.id)) == "platform_session_changed"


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
