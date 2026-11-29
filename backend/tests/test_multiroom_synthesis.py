import asyncio
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import worker
from app.adapters.douyinlive import CommentCandidate, RoomProbe, RoomStatus
from app.db import utc_now
from app.models import Faq, FaqVersion, Room, WorkspaceSettings
from app.provider_usage import WorkspaceProviderUsage
from app.runtime_models import DeviceSignal, LiveSession, PlaybackTask
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_operations import admin_token
from test_playback_latency import add_devices, add_scene, reply
from test_runtime import data, login, send
from test_worker import real_source_client, sample_audio


def add_reply(db, scene, now, text, *, current=True):
    task = reply(db, scene, now, status="queued")
    task.answer = text
    task.generation = scene.generation if current else scene.generation - 1
    task.dispatched_at = None
    task.voice_profile_id = db.get(WorkspaceSettings, scene.workspace_id).voice_profile_id
    return task.id


@pytest.fixture
def parallel_rooms(real_source_client, monkeypatch, request):
    client = real_source_client
    admin = admin_token(client)
    first, _, first_android, first_room = open_room(client, admin, "parallel-first")
    if getattr(request, "param", None) == "same-workspace":
        second, second_android = first, first_android
    else:
        second = data(send(client, "POST", "/admin/users", admin, {
            "username": "parallel-second", "workspace_name": "第二工作区", "valid_until": "2099-12-31",
        }), 201)
        second_android = login(client, second["username"], second["initial_password"], "android")
    second_key = "105000002"
    data(send(client, "POST", f"/admin/users/{second['id']}/room-grants", admin, {
        "room_key": second_key, "authorization_ref": "PARALLEL-LOCAL-TEST", "valid_until": "2099-12-31",
        "allow_playback": True,
    }), 201)
    second_room = data(send(client, "POST", "/rooms", second_android, {
        "room_key": second_key, "label": "第二直播间",
    }), 201)["id"]

    state = client.app.state
    now = utc_now()
    monkeypatch.setattr(worker, "utc_now", lambda: now)
    with state.session_factory.begin() as db:
        scene_ids = []
        for token, room_id in ((first_android, first_room), (second_android, second_room)):
            actor = authenticate_token(db, token, state.settings)
            device, _ = add_devices(db, actor)
            scene = add_scene(db, actor, room_id, device, now - timedelta(minutes=1))
            scene.platform_room_key = db.get(Room, room_id).room_key
            scene.status, scene.ended_at = "active", None
            scene.source_owner = str(uuid4())
            scene.source_expires_at = scene.lease_expires_at = now + timedelta(seconds=20)
            scene.lease_id = str(uuid4())
            db.add(DeviceSignal(device_id=device, workspace_id=actor.workspace_id, connection_id=str(uuid4()),
                                usb_ready=True, seen_at=now, route="USB"))
            scene_ids.append(scene.id)
    return state.session_factory, state.runtime_media, now, *scene_ids


def queue_three(sessions, now, first, second):
    with sessions.begin() as db:
        primary = db.get(LiveSession, first)
        other = db.get(LiveSession, second)
        return (
            add_reply(db, primary, now - timedelta(milliseconds=300), "首场请求"),
            add_reply(db, primary, now - timedelta(milliseconds=200), "首场排队"),
            add_reply(db, other, now - timedelta(milliseconds=100), "另一场回复"),
        )


def test_reply_claim_is_per_scene_and_expired_claim_rejects_old_result(parallel_rooms):
    sessions, media, now, first, second = parallel_rooms
    first_task, second_task, other_task = queue_three(sessions, now, first, second)
    old = worker.claim_generation(sessions, "reply")
    assert old.task_id == first_task
    assert worker.claim_generation(sessions, "reply").task_id == other_task
    assert worker.claim_generation(sessions, "reply") is None

    with sessions.begin() as db:
        db.get(PlaybackTask, first_task).generation_expires_at = now
    worker.finish_generation(sessions, old, media, audio=sample_audio())
    assert not (media / f"{first_task}.wav").exists()
    current = worker.claim_generation(sessions, "reply")
    assert current.task_id == first_task and current.worker != old.worker
    worker.finish_generation(sessions, old, media, audio=sample_audio())
    assert not (media / f"{first_task}.wav").exists()
    worker.finish_generation(sessions, current, media, audio=sample_audio())
    queued = worker.claim_generation(sessions, "reply")
    assert queued.task_id == second_task
    worker.finish_generation(sessions, queued, media, audio=sample_audio())
    with sessions.begin() as db:
        stale = add_reply(db, db.get(LiveSession, first), now - timedelta(seconds=1), "旧代次回复", current=False)
        db.get(PlaybackTask, other_task).generation_expires_at = now
    assert worker.claim_generation(sessions, "reply").task_id == other_task
    with sessions() as db:
        assert db.get(PlaybackTask, stale).status == "queued"

    with sessions.begin() as db:
        unusable = db.get(LiveSession, first)
        blocked_task = add_reply(db, unusable, now - timedelta(seconds=2), "设备失联前的回复")
        db.get(DeviceSignal, unusable.device_id).usb_ready = False
        db.get(PlaybackTask, other_task).generation_expires_at = now
    assert worker.claim_generation(sessions, "reply") is None
    assert worker.claim_generation(sessions, "reply").task_id == other_task
    with sessions() as db:
        assert db.get(LiveSession, first).status == "paused"
        assert db.get(PlaybackTask, blocked_task).status == "stopped"


def test_holding_one_rooms_tts_does_not_block_another_rooms_reply(parallel_rooms):
    sessions, media, now, first, second = parallel_rooms
    first_task, second_task, other_task = queue_three(sessions, now, first, second)

    async def run():
        release_first = asyncio.Event()
        second_room_spoke = asyncio.Event()
        follow_up_spoke = asyncio.Event()
        called = []

        class LocalTts:
            configured = True

            async def synthesize(self, text, _voice):
                called.append(text)
                if text == "首场请求":
                    await release_first.wait()
                if text == "另一场回复":
                    second_room_spoke.set()
                if text == "首场排队":
                    follow_up_spoke.set()
                return sample_audio()

        async def wait_until_ready(task_id):
            async with asyncio.timeout(3):
                while True:
                    with sessions() as db:
                        if db.get(PlaybackTask, task_id).status == "ready":
                            return
                    await asyncio.sleep(0.01)

        process = asyncio.create_task(worker.run_worker(sessions, object(), LocalTts(), media, reply_concurrency=2))
        try:
            await asyncio.wait_for(second_room_spoke.wait(), timeout=3)
            await wait_until_ready(other_task)
            assert called == ["首场请求", "另一场回复"]
            with sessions() as db:
                assert db.get(PlaybackTask, first_task).status == "generating"
                assert db.get(PlaybackTask, second_task).status == "queued"
                assert db.get(PlaybackTask, other_task).status == "ready"
            release_first.set()
            await asyncio.wait_for(follow_up_spoke.wait(), timeout=3)
            await wait_until_ready(second_task)
        finally:
            process.cancel()
            await asyncio.gather(process, return_exceptions=True)

    asyncio.run(run())
    assert all((media / f"{task_id}.wav").is_file() for task_id in (first_task, second_task, other_task))


@pytest.mark.parametrize("parallel_rooms", ["same-workspace"], indirect=True)
def test_busy_quota_reservation_retries_without_blocking_same_workspace_room(parallel_rooms, monkeypatch):
    sessions, media, now, first, second = parallel_rooms
    with sessions.begin() as db:
        primary, other = db.get(LiveSession, first), db.get(LiveSession, second)
        assert primary.workspace_id == other.workspace_id
        held = add_reply(db, primary, now - timedelta(milliseconds=200), "等待本场锁")
        free = add_reply(db, other, now - timedelta(milliseconds=100), "本场可用")
        subscription = worker.Subscription(other.id, other.generation, other.source_owner, other.platform_room_key)

    blocked = Event()
    release = Event()
    reserve = worker.reserve_generation_attempt

    def simulate_held_scene_lock(sessions, generation):
        if generation.task_id == held and not release.is_set():
            blocked.set()
            return "busy"
        return reserve(sessions, generation)

    monkeypatch.setattr(worker, "reserve_generation_attempt", simulate_held_scene_lock)

    async def run():
        calls = []

        async def speak(text, _voice):
            calls.append(text)
            return sample_audio()

        async def wait_for_ready(task_id):
            async with asyncio.timeout(3):
                while True:
                    with sessions() as db:
                        if db.get(PlaybackTask, task_id).status == "ready":
                            return
                    await asyncio.sleep(0.01)

        process = asyncio.create_task(worker.run_worker(
            sessions, object(), SimpleNamespace(configured=True, synthesize=speak), media, reply_concurrency=2,
        ))
        try:
            assert await asyncio.to_thread(blocked.wait, 3)
            assert await worker.worker_db(sessions, worker.maintain_source, subscription)
            await wait_for_ready(free)
            assert calls == ["本场可用"]
            with sessions() as db:
                waiting = db.get(PlaybackTask, held)
                assert waiting.status == "generating"
                generation_owner = waiting.generation_worker
                assert db.scalar(select(WorkspaceProviderUsage.used)) == 1
            release.set()
            await wait_for_ready(held)
            with sessions() as db:
                assert db.get(PlaybackTask, held).generation_worker == generation_owner
                assert db.scalar(select(WorkspaceProviderUsage.used)) == 2
            assert calls == ["本场可用", "等待本场锁"]
        finally:
            release.set()
            process.cancel()
            result, = await asyncio.gather(process, return_exceptions=True)
            assert isinstance(result, asyncio.CancelledError), result

    asyncio.run(run())


def test_blocking_one_rooms_database_work_does_not_block_another_attended_reply(parallel_rooms, monkeypatch):
    sessions, media, now, first, second = parallel_rooms
    rooms = {}
    with sessions.begin() as db:
        for scene_id in (first, second):
            scene = db.get(LiveSession, scene_id)
            rooms[scene_id] = (scene.platform_room_key, scene.platform_session_id)
            scene.status = "starting"
            scene.source_owner = None
        scene = db.get(LiveSession, second)
        faq = Faq(workspace_id=scene.workspace_id, room_id=scene.room_id, question="另一场有库存吗", answer="还有库存。",
                  draft_revision=1, published_revision=1, published_at=now)
        db.add(faq)
        db.flush()
        db.add(FaqVersion(faq_id=faq.id, workspace_id=scene.workspace_id, room_id=scene.room_id, revision=1,
                          question=faq.question, answer=faq.answer, published_at=now))

    blocked = Event()
    release = Event()
    fallback = Event()
    original = worker.record_comment

    def record(*args, **kwargs):
        if args[1].session_id == first:
            blocked.set()
            if not release.wait(3):
                fallback.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(worker, "record_comment", record)

    async def run():
        by_room = dict(rooms.values())
        active = {room: asyncio.Event() for room in by_room}
        comments = {room: asyncio.Queue() for room in by_room}

        async def probe(room):
            return RoomProbe("online", by_room[room], True)

        async def events(room, **_timing):
            yield RoomStatus("ROOM_ONLINE", "online", room, now)
            active[room].set()
            yield await comments[room].get()
            await asyncio.Event().wait()

        async def speak(_text, _voice):
            return sample_audio()

        process = asyncio.create_task(worker.run_worker(
            sessions, SimpleNamespace(probe=probe, events=events), SimpleNamespace(configured=True, synthesize=speak), media,
        ))
        try:
            async with asyncio.timeout(6):
                await asyncio.gather(*(signal.wait() for signal in active.values()))
                first_room, first_platform = rooms[first]
                other_room, other_platform = rooms[second]
                comments[first_room].put_nowait(CommentCandidate("首场问题", "101", now, now, first_platform, True))
                assert await asyncio.to_thread(blocked.wait, 4)
                comments[other_room].put_nowait(CommentCandidate("另一场有库存吗", "102", now, now, other_platform, True))
                while True:
                    with sessions() as db:
                        task = db.scalar(select(PlaybackTask).where(PlaybackTask.session_id == second))
                        if task is not None and task.status == "ready":
                            assert task.answer == "还有库存。"
                            break
                    await asyncio.sleep(0.01)
                assert not fallback.is_set(), "the other room waited for the first room's database call"
        finally:
            release.set()
            process.cancel()
            await asyncio.gather(process, return_exceptions=True)

    asyncio.run(run())
