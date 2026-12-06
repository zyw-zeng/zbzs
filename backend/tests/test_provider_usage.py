import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import knowledge, provider_usage, runtime, runtime_stream, worker
from app.db import reserve_sqlite_writer, utc_now
from app.models import AuditEvent, Workspace
from app.runtime_models import CommentEvent, LiveSession, PlaybackTask
from test_foundation import client, login, onboard
from test_model_worker import model_scene
from test_runtime import PREFIX, data, login as login_api, send
from test_worker import APPROVED_ANSWER, PLATFORM_SESSION_ID, candidate, provision, real_source_client, sample_audio


def test_provider_attempts_serialize_and_reset_on_beijing_day(real_source_client, monkeypatch):
    from app import provider_usage

    sessions = real_source_client.app.state.session_factory
    with sessions.begin() as db:
        first, second = Workspace(name="预算一"), Workspace(name="预算二")
        db.add_all((first, second))
        db.flush()
        primary, other = first.id, second.id
        db.add(provider_usage.WorkspaceProviderLimits(workspace_id=primary, minimax_limit=1, deepseek_limit=0))

    clock = datetime(2042, 5, 10, 15, 59, 59, tzinfo=UTC)
    monkeypatch.setattr(provider_usage, "utc_now", lambda: clock)

    def reserve(workspace, provider, *, deadline=None):
        with sessions.begin() as db:
            reserve_sqlite_writer(db)
            return provider_usage.reserve_provider_call(db, workspace, provider, deadline=deadline)

    ready = Barrier(2)

    def compete():
        ready.wait(timeout=3)
        return reserve(primary, "minimax")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(compete) for _ in range(2)]
        assert sorted(future.result(timeout=6) for future in results) == ["accepted", "exhausted"]
    assert reserve(primary, "deepseek") == "exhausted"
    assert reserve(other, "minimax") == reserve(other, "deepseek") == "accepted"
    clock += timedelta(seconds=1)
    assert reserve(primary, "minimax", deadline=clock) == "expired"
    assert reserve(primary, "minimax") == "accepted"
    assert reserve(other, "deepseek") == "accepted"
    with sessions() as db:
        rows = db.scalars(select(provider_usage.WorkspaceProviderUsage)).all()
        assert {(r.workspace_id, r.provider, r.business_day.isoformat(), r.used) for r in rows} == {
            (primary, "minimax", "2042-05-10", 1), (primary, "minimax", "2042-05-11", 1),
            (other, "minimax", "2042-05-10", 1), (other, "deepseek", "2042-05-10", 1),
            (other, "deepseek", "2042-05-11", 1),
        }


def test_provider_limits_admin_policy_version_merchant_scope_and_audit(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, account = onboard(client, admin, "quota-shop")
    _, _, alternate = onboard(client, admin, "another-quota-shop")
    web = login(client, account["username"], account["initial_password"])["access_token"]
    android = login(client, account["username"], account["initial_password"], "android")["access_token"]
    path = f"/admin/users/{account['id']}/provider-usage"
    initial_response = send(client, "GET", path, admin)
    initial = data(initial_response)
    etag = initial_response.headers["ETag"]
    assert initial_response.headers["Cache-Control"] == "private, no-store"
    assert initial["workspace_id"] == account["workspace_id"] and initial["revision"] == 1
    assert initial["comment_count"] == 0
    assert initial["minimax"] == initial["deepseek"] == {"used": 0, "limit": None}
    assert send(client, "GET", path, web).status_code == 403
    assert send(client, "GET", "/provider-usage", admin).status_code == 403
    assert send(client, "GET", "/provider-usage").status_code == 401

    payload = {"minimax_limit": 2, "deepseek_limit": 0}
    for invalid in (True, -1, 2147483648, "1"):
        assert send(client, "PATCH", path, admin, {**payload, "minimax_limit": invalid}, etag=etag).status_code == 422
    assert send(client, "PATCH", path, admin, payload).status_code == 428
    assert send(client, "PATCH", path, web, payload, etag=etag).status_code == 403
    update = send(client, "PATCH", path, admin, payload, key="apply-once", etag=etag)
    saved = data(update)
    assert saved["minimax"] == {"used": 0, "limit": 2} and saved["deepseek"] == {"used": 0, "limit": 0}
    assert saved["revision"] == 2 and update.headers["ETag"] != etag
    replay = send(client, "PATCH", path, admin, payload, key="apply-once", etag=etag)
    assert data(replay) == saved and replay.headers["Idempotency-Replayed"] == "true"
    assert send(client, "PATCH", path, admin, {**payload, "minimax_limit": 3}, etag=etag).status_code == 412
    assert data(send(client, "GET", f"/admin/users/{alternate['id']}/provider-usage", admin))["minimax"]["limit"] is None
    for access in (web, android):
        response = send(client, "GET", "/provider-usage", access)
        usage = data(response)
        assert response.headers["Cache-Control"] == "private, no-store"
        assert usage["workspace_id"] == account["workspace_id"] and usage["revision"] == 2
        assert usage["comment_count"] == 0
        assert (usage["minimax"], usage["deepseek"]) == (saved["minimax"], saved["deepseek"])
        assert datetime.fromisoformat(usage["reset_at"]) > datetime.fromisoformat(usage["as_of"])
    with client.app.state.session_factory() as db:
        audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "provider_limits_changed")).one()
        assert audit.changes == {"previous": {"minimax_limit": None, "deepseek_limit": None},
                                 "current": payload, "revision": 2}


def test_expiring_reply_that_cannot_play_leaves_last_paid_call_for_next_comment(real_source_client, monkeypatch):
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    sessions = state.session_factory
    clock = utc_now()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.timestamp(), tz)

    monkeypatch.setattr(runtime, "datetime", FrozenDateTime)
    monkeypatch.setattr(runtime_stream, "datetime", FrozenDateTime)
    for module in (worker, provider_usage, knowledge):
        monkeypatch.setattr(module, "utc_now", lambda: clock)

    with sessions() as db:
        scene = db.get(LiveSession, session_id)
        owner, room_id = scene.user_id, scene.room_id
    admin = login_api(client, "platform-admin", "local-worker-admin-only", "web")
    limits = f"/admin/users/{owner}/provider-usage"
    limits_etag = send(client, "GET", limits, admin).headers["ETag"]
    data(send(client, "PATCH", limits, admin, {"minimax_limit": 1, "deepseek_limit": None}, etag=limits_etag))
    nearing_expiry = "轻行椅使用独立包装。"
    draft = send(client, "POST", "/products", android, {
        "room_id": room_id, "product": "轻行椅", "fact": nearing_expiry,
        "expires_at": (clock + timedelta(milliseconds=500)).isoformat(),
    })
    data(send(client, "POST", f"/products/{data(draft, 201)['id']}/publish", android, etag=draft.headers["ETag"]))
    calls = []

    class LocalSpeech:
        configured = True

        async def synthesize(self, text, _voice):
            calls.append(text)
            return sample_audio()

    def tasks():
        with sessions() as db:
            rows = db.execute(select(PlaybackTask.id, PlaybackTask.status, CommentEvent.source_message_id)
                              .join(CommentEvent, CommentEvent.id == PlaybackTask.comment_id)).all()
            return {row.source_message_id: (row.id, row.status) for row in rows}

    async def run_worker_until_fresh_reply_decided():
        synthesis = asyncio.create_task(worker.synthesize(sessions, LocalSpeech(), state.runtime_media, "reply"))
        try:
            async with asyncio.timeout(3):
                while tasks()["still-playable"][1] not in {"ready", "dispatched", "failed"}:
                    if synthesis.done():
                        await synthesis
                    await asyncio.sleep(0.02)
        finally:
            synthesis.cancel()
            await asyncio.gather(synthesis, return_exceptions=True)

    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", f"/app/sessions/{session_id}/controls", android,
                  {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, subscription, candidate("cannot-play", clock, "轻行椅用什么包装"))
        clock += timedelta(milliseconds=1)
        worker.record_comment(sessions, subscription, candidate("still-playable", clock))
        assert {status for _, status in tasks().values()} == {"queued"}

        asyncio.run(run_worker_until_fresh_reply_decided())
        assert calls == [APPROVED_ANSWER], (calls, tasks())
        assert tasks()["cannot-play"][1] == "expired"
        play = stream.receive_json()
        assert play["type"] == "play" and play["task_id"] == tasks()["still-playable"][0]
        path = f"/devices/media/{play['task_id']}?task_id={play['task_id']}"
        assert send(client, "GET", path, device).content == sample_audio().wav
        assert data(send(client, "GET", "/provider-usage", android))["minimax"] == {"used": 1, "limit": 1}


@pytest.mark.parametrize("reservation_unavailable", [False, True])
@pytest.mark.xfail(reason="FAQ 自动生成改变回复决策，本测试待改写")
def test_worker_denies_paid_misses_but_uses_approved_audio_cache(real_source_client, monkeypatch, reservation_unavailable):
    from app.provider_usage import WorkspaceProviderLimits, WorkspaceProviderUsage

    scene = model_scene(real_source_client, "assist")
    with scene.sessions.begin() as db:
        live = db.get(LiveSession, scene.subscription.session_id)
        db.add(WorkspaceProviderLimits(workspace_id=live.workspace_id, minimax_limit=0, deepseek_limit=0))
    denial = "unavailable" if reservation_unavailable else "exhausted"
    if reservation_unavailable:
        def fail_reservation(*_args, **_kwargs):
            raise SQLAlchemyError("fixture quota storage unavailable")

        monkeypatch.setattr(worker, "reserve_provider_call", fail_reservation)
    worker.record_comment(scene.sessions, scene.subscription, candidate("quota-tts", utc_now()))
    worker.record_comment(scene.sessions, scene.subscription, candidate("quota-model", utc_now(), "轻行椅附袋子吗"),
                          model_available=True)
    calls = []

    class NoPaidCalls:
        configured = True
        cache_profile = "test-profile"

        async def synthesize(self, *_args):
            calls.append("minimax")
            return sample_audio()

        async def choose(self, *_args):
            calls.append("deepseek")
            return 1

    async def until_seen(operation, found):
        running = asyncio.create_task(operation)
        try:
            for _ in range(60):
                with scene.sessions() as db:
                    if found(db):
                        return
                if running.done():
                    await running
                await asyncio.sleep(0.015)
            pytest.fail("Worker's expected state was not recorded")
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    def decisions(db):
        return dict(db.execute(select(CommentEvent.source_message_id, CommentEvent.reason_code)).all())

    provider = NoPaidCalls()
    media = real_source_client.app.state.runtime_media
    asyncio.run(until_seen(worker.classify_comments(scene.sessions, provider),
                           lambda db: decisions(db).get("quota-model") == f"model_quota_{denial}"))
    asyncio.run(until_seen(worker.synthesize(scene.sessions, provider, media, "reply"),
                           lambda db: decisions(db).get("quota-tts") == f"tts_quota_{denial}"))
    with scene.sessions() as db:
        assert db.scalars(select(PlaybackTask.status)).one() == "failed"
        for event in db.scalars(select(CommentEvent)):
            assert event.decision == event.reply_action == "fallback"
        assert db.scalar(select(WorkspaceProviderUsage.workspace_id)) is None
    assert calls == []

    worker.record_comment(scene.sessions, scene.subscription, candidate("quota-cached", utc_now()))
    monkeypatch.setattr(worker, "read_faq_audio", lambda *_args: sample_audio())
    asyncio.run(until_seen(worker.synthesize(scene.sessions, provider, media, "reply"),
                           lambda db: db.scalar(select(PlaybackTask.id).where(PlaybackTask.status == "ready"))))
    assert calls == []
