import asyncio
import hashlib
import time
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import worker
from app.db import utc_now
from app.faq_audio import FaqAudio
from app.launch import TOOLS
from app.models import Faq, RoomGrant
from app.prewarm_faq import main as prewarm_command
from app.provision import main as provision_command
from app.runtime_models import PlaybackTask
from test_runtime import PREFIX, data, send
from test_worker import APPROVED_ANSWER, PLATFORM_SESSION_ID, ROOM_KEY, candidate, provision, real_source_client, sample_audio


SCOPE = ["--workspace", "worker-merchant", "--actor", "platform-admin", "--room-key", ROOM_KEY]


class FakeSpeech:
    configured = True
    cache_profile = "a" * 64

    def __init__(self):
        self.calls = []

    async def synthesize(self, text, voice_id):
        self.calls.append((text, voice_id))
        return sample_audio()


def test_prepared_faq_audio_is_used_through_the_device_channel(real_source_client, monkeypatch, capsys):
    assert "prewarm_faq" in TOOLS
    client = real_source_client
    android, device, session_id = provision(client)
    state = client.app.state
    provider = FakeSpeech()
    assert prewarm_command(SCOPE, settings=state.settings, tts=provider) == 0
    assert provider.calls == []
    assert prewarm_command(SCOPE + ["--apply"], settings=state.settings, tts=provider) == 0
    assert provider.calls == [(APPROVED_ANSWER, "female-shaonv")]
    assert prewarm_command(SCOPE + ["--apply"], settings=state.settings, tts=provider) == 0
    assert len(provider.calls) == 1
    assert APPROVED_ANSWER not in capsys.readouterr().out

    sessions = state.session_factory
    session = f"/app/sessions/{session_id}"
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", session + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        worker.record_comment(sessions, subscription, candidate("prewarmed-reply", utc_now()))

        claim = worker.claim_generation

        class Processed(Exception):
            pass

        pending = True

        def claim_once(*args):
            nonlocal pending
            if not pending:
                raise Processed
            pending = False
            return claim(*args)

        monkeypatch.setattr(worker, "claim_generation", claim_once)
        with pytest.raises(Processed):
            asyncio.run(worker.synthesize(sessions, provider, state.runtime_media, "reply"))
        assert len(provider.calls) == 1
        task = stream.receive_json()
        assert task["type"] == "play"
        audio = send(client, "GET", f"/devices/media/{task['task_id']}?task_id={task['task_id']}", device)
        assert audio.status_code == 200 and audio.content == sample_audio().wav
        assert hashlib.sha256(audio.content).hexdigest() == task["payload"]["sha256"]
        identity = {key: task[key] for key in ("task_id", "session_id", "generation", "lease_id")}
        for number, status in enumerate(("accepted", "playing", "completed"), 1):
            stream.send_json({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                              "ack_seq": number, "payload": {"status": status}})
        for _ in range(30):
            with sessions() as db:
                task_state = db.get(PlaybackTask, task["task_id"]).status
            if task_state == "completed":
                break
            time.sleep(0.025)
        assert task_state == "completed"

        with sessions() as db:
            faq_id = db.scalar(select(Faq.id))
            assert db.get(FaqAudio, faq_id) is not None
        path = f"/faq/{faq_id}"
        tag = send(client, "GET", path, android).headers["ETag"]
        data(send(client, "POST", path + "/withdraw", android, etag=tag))
        with sessions() as db:
            assert db.get(FaqAudio, faq_id) is None


@pytest.mark.xfail(reason="房间授权管理已移除，grant 变更场景需改用内部 revoke_room 触发")
@pytest.mark.parametrize("change", ["publish", "revoke"])
def test_faq_prewarm_skips_audio_if_content_or_grant_changed_during_synthesis(real_source_client, change):
    client = real_source_client
    android, _, _ = provision(client)
    state = client.app.state
    sessions = state.session_factory
    with sessions() as db:
        faq_id = db.scalar(select(Faq.id))
    path = f"/faq/{faq_id}"

    class ChangingSpeech(FakeSpeech):
        async def synthesize(self, text, voice_id):
            if change == "publish":
                tag = send(client, "GET", path, android).headers["ETag"]
                updated = send(client, "PATCH", path, android, {"answer": "新版已审核答复。"}, etag=tag)
                data(updated)
                data(send(client, "POST", path + "/publish", android, etag=updated.headers["ETag"]))
            else:
                assert provision_command(["room-revoke", *SCOPE, "--authorization-ref", "TEST-REVOKE"],
                                         settings=state.settings) == 0
            return await super().synthesize(text, voice_id)

    provider = ChangingSpeech()
    assert prewarm_command(SCOPE + ["--apply"], settings=state.settings, tts=provider) == 0
    assert provider.calls == [(APPROVED_ANSWER, "female-shaonv")]
    with sessions() as db:
        assert db.get(FaqAudio, faq_id) is None
    if change == "publish":
        new_provider = FakeSpeech()
        assert prewarm_command(SCOPE + ["--apply"], settings=state.settings, tts=new_provider) == 0
        assert new_provider.calls == [("新版已审核答复。", "female-shaonv")]
        assert provision_command(["room-revoke", *SCOPE, "--authorization-ref", "TEST-REVOKE"],
                                 settings=state.settings) == 0
        with sessions() as db:
            assert db.get(FaqAudio, faq_id) is None


def test_faq_prewarm_denies_shadow_only_room_before_calling_provider(real_source_client):
    client = real_source_client
    provision(client)
    state = client.app.state
    with state.session_factory.begin() as db:
        db.scalar(select(RoomGrant).where(RoomGrant.room_key == ROOM_KEY)).allow_playback = False
    tts = FakeSpeech()
    assert prewarm_command(SCOPE + ["--apply"], settings=state.settings, tts=tts) == 2
    assert tts.calls == []
