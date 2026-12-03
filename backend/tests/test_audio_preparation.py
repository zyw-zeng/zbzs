import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest

from sqlalchemy import func, select

from app import audio_preparation, voice_preview, worker
from app.adapters.cosyvoice import CosyVoiceTTS
from app.adapters.minimax import MiniMaxTTS, TtsError
from app.adapters.qwen_tts import QwenTTS
from app.tts_router import TTSRouter
from app.db import utc_now
from app.faq_audio import FaqAudio
from app.models import Membership, RoomGrant
from app.prewarm_faq import main as prewarm_faq
from app.runtime_models import PlaybackTask
from test_audio_readiness import open_room
from test_model_worker import model_scene
from test_operations import admin_token
from test_runtime import data, login, send
from test_worker import ROOM_KEY, candidate, real_source_client, sample_audio


class LocalSpeech:
    configured = True
    cache_profile = MiniMaxTTS().cache_profile

    def __init__(self, pause=False):
        self.calls = []
        self.pause = pause
        self.started = Event()
        self.release = Event()

    async def synthesize(self, text, provider_voice_id):
        self.calls.append((text, provider_voice_id))
        self.started.set()
        if self.pause:
            assert await asyncio.to_thread(self.release.wait, 10)
        return sample_audio()


def mock_speech(monkeypatch, *, pause=False):
    speech = LocalSpeech(pause=pause)
    monkeypatch.setattr(TTSRouter, "from_env", classmethod(lambda _cls: TTSRouter(speech, CosyVoiceTTS(), QwenTTS())))
    return speech


def readiness(client, room_id, web):
    response = send(client, "GET", f"/rooms/{room_id}/audio-readiness", web)
    assert response.headers["Cache-Control"] == "private, no-store"
    return data(response)


def publish_faq(client, web, room_id, question, answer):
    draft = send(client, "POST", "/faq", web, {"room_id": room_id, "question": question, "answer": answer})
    path = f"/faq/{data(draft, 201)['id']}"
    published = send(client, "POST", path + "/publish", web, etag=draft.headers["ETag"])
    data(published)
    return path, published.headers["ETag"]


def prepare(client, room, token, kind, revision, key):
    return send(client, "POST", f"/rooms/{room}/audio-preparation", token,
                {"kind": kind, "settings_revision": revision}, key=key)


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


def assert_counts(result, *, pending, stored, cached=0, stale=0):
    assert result["status"] == "completed" and result["source"] == "provider"
    assert (result["pending"], result["stored"], result["cached"], result["stale"], result["failed"]) == (
        pending, stored, cached, stale, 0,
    )


def test_manual_audio_entrances_share_quota_and_keep_cache_available(real_source_client, monkeypatch, capsys):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "manual-audio-quota")
    speech = mock_speech(monkeypatch)
    settings = data(send(client, "GET", "/settings", web))
    voice = f"/voice-profiles/{settings['voice_profile_id']}/preview"
    limits = f"/admin/users/{owner['id']}/provider-usage"

    def allow(limit):
        current = send(client, "GET", limits, admin)
        return data(send(client, "PATCH", limits, admin, {"minimax_limit": limit, "deepseek_limit": 0},
                         etag=current.headers["ETag"]))

    allow(0)
    error(send(client, "POST", voice, web), 429, "tts_quota_exhausted")
    assert speech.calls == []
    allow(2)
    preview = data(send(client, "POST", voice, web))
    assert len(speech.calls) == 1
    for n in range(2):
        publish_faq(client, web, room, f"问题{n}？", f"回答{n}。")

    batch = data(prepare(client, room, web, "faq", settings["revision"], "quota-batch"))
    assert batch["pending"] == 2 and batch["stored"] == batch["quota_exhausted"] == 1
    assert batch["failed"] == 0
    assert data(prepare(client, room, web, "faq", settings["revision"], "quota-batch")) == batch
    assert data(send(client, "POST", voice, android))["sha256"] == preview["sha256"]
    assert len(speech.calls) == 2
    usage = data(send(client, "GET", "/provider-usage", android))
    assert usage["minimax"] == {"used": 2, "limit": 2}
    assert usage["deepseek"] == {"used": 0, "limit": 0}

    scope = ["--workspace", owner["username"], "--actor", "platform-admin", "--room-key", ROOM_KEY]

    def run(apply):
        code = prewarm_faq(scope + (["--apply"] if apply else []),
                           settings=client.app.state.settings, tts=speech)
        return code, json.loads(capsys.readouterr().out)

    code, planned = run(False)
    assert code == 0 and planned["pending"] == 1 and planned["quota_exhausted"] == 0
    code, denied = run(True)
    assert code == 1 and denied["cached"] == denied["quota_exhausted"] == 1
    assert len(speech.calls) == 2

    async def fail(text, provider_voice_id):
        speech.calls.append((text, provider_voice_id))
        raise TtsError("tts_upstream_error")

    monkeypatch.setattr(speech, "synthesize", fail)
    allow(3)
    code, failed = run(True)
    assert code == 1 and failed["failed"] == 1 and failed["quota_exhausted"] == 0
    code, denied = run(True)
    assert code == 1 and denied["quota_exhausted"] == 1 and len(speech.calls) == 3
    assert data(send(client, "GET", "/provider-usage", web))["minimax"] == {"used": 3, "limit": 3}


def test_worker_and_preview_compete_for_the_last_minimax_call(real_source_client, monkeypatch):
    client = real_source_client
    scene = model_scene(client, "off")
    admin = admin_token(client)
    owner, = data(send(client, "GET", "/admin/users", admin))["items"]
    path = f"/admin/users/{owner['id']}/provider-usage"
    tag = send(client, "GET", path, admin).headers["ETag"]
    data(send(client, "PATCH", path, admin, {"minimax_limit": 1, "deepseek_limit": None}, etag=tag))
    settings = data(send(client, "GET", "/settings", scene.android))
    preview = f"/voice-profiles/{settings['voice_profile_id']}/preview"
    speech = mock_speech(monkeypatch)
    rendezvous = Barrier(2)

    def compete(operation):
        def enter(*args, **kwargs):
            rendezvous.wait(timeout=5)
            return operation(*args, **kwargs)
        return enter

    monkeypatch.setattr(voice_preview, "read_or_reserve", compete(voice_preview.read_or_reserve))
    monkeypatch.setattr(worker, "reserve_generation_attempt", compete(worker.reserve_generation_attempt))
    worker.record_comment(scene.sessions, scene.subscription, candidate("last-call", utc_now()))

    async def synthesize_reply():
        task = asyncio.create_task(worker.synthesize(scene.sessions, speech, client.app.state.runtime_media, "reply"))
        try:
            async with asyncio.timeout(7):
                while True:
                    if task.done():
                        await task
                    with scene.sessions() as db:
                        status = db.scalar(select(PlaybackTask.status))
                    if status in {"failed", "ready"}:
                        return status
                    await asyncio.sleep(0.025)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        reply = pool.submit(asyncio.run, synthesize_reply())
        audition = pool.submit(send, client, "POST", preview, scene.android)
        response = audition.result(timeout=10)
        assert (response.status_code, reply.result(timeout=10)) in {(200, "failed"), (429, "ready")}
        if response.status_code == 429:
            error(response, 429, "tts_quota_exhausted")
    assert len(speech.calls) == 1
    assert data(send(client, "GET", "/provider-usage", scene.android))["minimax"] == {"used": 1, "limit": 1}


def test_web_preparation_uses_published_revisions_and_caps_replay_and_scope(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "audio-prep-owner")
    _, outsider, _, _ = open_room(client, admin, "audio-prep-other")
    speech = mock_speech(monkeypatch)
    clock = utc_now()
    monkeypatch.setattr(audio_preparation, "utc_now", lambda: clock)

    faq_answers = ["回答一。", "回答二。", "回答三。", "回答四。"]
    for number, answer in enumerate(faq_answers, 1):
        path, etag = publish_faq(client, web, room, f"问题{number}？", answer)
    data(send(client, "PATCH", path, web, {"answer": "未发布的新答复。"}, etag=etag))
    data(send(client, "POST", "/faq", web, {"room_id": room, "question": "草稿？", "answer": "仅有草稿。"}), 201)

    lines = ["欢迎来到直播间。", "先看包装。", "下面介绍收纳。", "感谢观看。"]
    draft = send(client, "POST", "/narration", web, {"room_id": room, "label": "现场讲解", "lines": lines, "interval_seconds": 10})
    script_path = f"/narration/{data(draft, 201)['id']}"
    script = send(client, "POST", script_path + "/publish", web, etag=draft.headers["ETag"])
    data(script)
    data(send(client, "PATCH", script_path, web, {"lines": ["未发布的新讲解。"]}, etag=script.headers["ETag"]))

    settings = send(client, "GET", "/settings", web)
    old_revision = data(settings)["revision"]
    before = readiness(client, room, web)
    assert before["preparation"] == {"status": "available", "batch_limit": 3, "settings_revision": old_revision}
    assert before["faq"] == before["narration"] == {"published": 4, "prepared": 0}
    assert not speech.calls

    revision = data(send(client, "PATCH", "/settings", web, {"reply_model_mode": "observe"}, etag=settings.headers["ETag"]))["revision"]
    assert readiness(client, room, web)["preparation"]["settings_revision"] == revision
    error(prepare(client, room, web, "faq", old_revision, "stale-settings"), 409, "audio_preparation_scope_changed")
    error(prepare(client, room, admin, "faq", revision, "admin-not-merchant"), 403, "permission_denied")
    error(prepare(client, room, android, "faq", revision, "android-read-only"), 403, "permission_denied")
    error(prepare(client, room, outsider, "faq", revision, "foreign-workspace"), 404, "resource_not_found")

    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
        grant_id = grant.id
        grant.allow_playback = False
    assert readiness(client, room, web)["preparation"] is None
    error(prepare(client, room, web, "faq", revision, "observation-only"), 403, "room_authorization_required")
    with sessions.begin() as db:
        db.get(RoomGrant, grant_id).allow_playback = True
    assert not speech.calls

    first = prepare(client, room, web, "faq", revision, "batch-faq-first")
    result = data(first)
    assert result["room_id"] == room and result["kind"] == "faq"
    assert_counts(result, pending=3, stored=3)
    assert first.headers["Cache-Control"] == "private, no-store"
    assert readiness(client, room, web)["faq"] == {"published": 4, "prepared": 3}
    replay = prepare(client, room, web, "faq", revision, "batch-faq-first")
    assert data(replay) == result and replay.headers["Idempotency-Replayed"] == "true"
    assert len(speech.calls) == 3
    error(prepare(client, room, web, "narration", revision, "batch-faq-first"), 409, "idempotency_conflict")

    clock += timedelta(seconds=16)
    tail = data(prepare(client, room, web, "faq", revision, "batch-faq-tail"))
    assert_counts(tail, pending=1, stored=1, cached=3)
    assert {text for text, _ in speech.calls} == set(faq_answers)
    assert readiness(client, room, web)["faq"] == {"published": 4, "prepared": 4}

    clock += timedelta(seconds=16)
    narration = data(prepare(client, room, web, "narration", revision, "batch-narration"))
    assert narration["kind"] == "narration"
    assert_counts(narration, pending=3, stored=3)
    assert [text for text, _ in speech.calls[4:]] == lines[:3]
    assert readiness(client, room, web)["narration"] == {"published": 4, "prepared": 3}


@pytest.mark.xfail(reason="房间授权管理已移除，需改用内部 revoke_room 触发")
def test_inflight_preparation_replays_waiting_and_discards_audio_after_revoke(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    owner, web, _, room = open_room(client, admin, "audio-prep-revoke")
    member, _, _, _ = open_room(client, admin, "audio-prep-member")
    with client.app.state.session_factory.begin() as db:
        db.delete(db.get(Membership, (member["workspace_id"], member["id"])))
        db.add(Membership(workspace_id=owner["workspace_id"], user_id=member["id"], role="member"))
    member_web = login(client, member["username"], member["initial_password"], "web")
    speech = mock_speech(monkeypatch, pause=True)
    publish_faq(client, web, room, "何时开放？", "现在可以查看。")
    revision = readiness(client, room, web)["preparation"]["settings_revision"]
    grants = f"/admin/users/{owner['id']}/room-grants"
    grant, = [row for row in data(send(client, "GET", grants, admin))["items"] if row["room_key"] == ROOM_KEY]

    with ThreadPoolExecutor(max_workers=1) as executor:
        launched = executor.submit(prepare, client, room, web, "faq", revision, "ongoing-preparation")
        try:
            assert speech.started.wait(5)
            retry = prepare(client, room, web, "faq", revision, "ongoing-preparation")
            running = data(retry, 202)
            assert retry.headers["Idempotency-Replayed"] == "true"
            assert retry.headers["Cache-Control"] == "private, no-store"
            assert running["status"] == "running" and running["retry_after_seconds"] == 2
            assert running["pending"] == 1 and running["stored"] == 0 and running["expires_at"].endswith("Z")
            busy = error(prepare(client, room, web, "faq", revision, "another-preparation"), 429, "audio_preparation_busy")
            assert 1 <= busy["details"]["retry_after_seconds"] <= 60 and len(speech.calls) == 1
            error(prepare(client, room, member_web, "faq", revision, "ongoing-preparation"), 429, "audio_preparation_busy")
            revoked = send(client, "POST", f"{grants}/{grant['id']}/revoke", admin,
                           {"authorization_ref": "LOCAL-PREPARATION-REVOKE"}, etag=grant["etag"])
            assert data(revoked)["status"] == "revoked"
        finally:
            speech.release.set()
        finished = data(launched.result(timeout=5))

    assert_counts(finished, pending=1, stored=0, stale=1)
    assert len(speech.calls) == 1
    with client.app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(FaqAudio)) == 0
    assert readiness(client, room, web)["preparation"] is None
    replay = prepare(client, room, web, "faq", revision, "ongoing-preparation")
    assert data(replay) == finished and replay.headers["Idempotency-Replayed"] == "true"


def test_expired_batch_allows_new_confirmation_and_discards_late_provider_result(real_source_client, monkeypatch):
    client = real_source_client
    _, web, _, room = open_room(client, admin_token(client), "audio-prep-expired")
    speech = mock_speech(monkeypatch, pause=True)
    clock = utc_now()
    monkeypatch.setattr(audio_preparation, "utc_now", lambda: clock)
    publish_faq(client, web, room, "营业时间？", "现在营业。")
    revision = readiness(client, room, web)["preparation"]["settings_revision"]

    with ThreadPoolExecutor(max_workers=1) as executor:
        old = executor.submit(prepare, client, room, web, "faq", revision, "expired-preparation")
        try:
            assert speech.started.wait(5)
            clock += audio_preparation.BATCH_TTL
            replay = data(prepare(client, room, web, "faq", revision, "expired-preparation"))
            assert replay["status"] == "expired" and replay["stored"] == 0 and len(speech.calls) == 1
            speech.pause = False
            fresh = data(prepare(client, room, web, "faq", revision, "replacement-preparation"))
            assert_counts(fresh, pending=1, stored=1)
        finally:
            speech.release.set()
        finished = data(old.result(timeout=5))

    assert finished["status"] == "expired" and finished["stale"] == 1 and finished["stored"] == 0
    assert len(speech.calls) == 2
    assert readiness(client, room, web)["faq"] == {"published": 1, "prepared": 1}
