import asyncio
import hashlib
import io
import json
import wave

import pytest
from sqlalchemy import func, select

from app import worker
from app.adapters.minimax import AudioResult
from app.launch import TOOLS
from app.models import RoomGrant
from app.provision import main as provision_command
from test_narration_runtime import complete, next_generation
from test_runtime import PREFIX, data, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, provision, real_source_client


SCOPE = ["--workspace", "worker-merchant", "--actor", "platform-admin", "--room-key", ROOM_KEY]
LINES = ("欢迎来到直播间。", "这款椅子可以折叠。")


def audio_at(duration_ms, marker=1):
    audio = io.BytesIO()
    with wave.open(audio, "wb") as output:
        output.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        output.writeframes(bytes((marker, 0)) * (duration_ms * 24))
    return AudioResult(audio.getvalue(), duration_ms)


class Speech:
    configured = True
    cache_profile = "a" * 64

    def __init__(self, *, duration_ms=20):
        self.calls = []
        self.duration_ms = duration_ms

    async def synthesize(self, text, voice_id):
        self.calls.append((text, voice_id))
        return audio_at(self.duration_ms, LINES.index(text) + 1)


def publish_script(client, android, session_id, lines=LINES):
    room_id = data(send(client, "GET", f"/app/sessions/{session_id}", android))["room_id"]
    draft = send(client, "POST", "/narration", android, {
        "room_id": room_id, "label": "直播讲解", "lines": list(lines), "interval_seconds": 60,
    })
    script_id = data(draft, 201)["id"]
    path = f"/narration/{script_id}"
    response = send(client, "POST", path + "/publish", android, etag=draft.headers["ETag"])
    data(response)
    return path, response.headers["ETag"]


@pytest.mark.xfail(reason="讲解稿顺序播放已迁移为「商品属性生成讲解话术」随机播放，本测试待改写")
def test_prewarmed_narration_is_delivered_in_publication_order_after_worker_start(real_source_client, monkeypatch, capsys):
    client = real_source_client
    assert "prewarm_narration" in TOOLS
    from app.narration_audio import NarrationAudio
    from app.prewarm_narration import main as prewarm

    android, device, session_id = provision(client)
    script, tag = publish_script(client, android, session_id)
    state = client.app.state
    speech = Speech()
    assert prewarm(SCOPE, settings=state.settings, tts=speech) == 0
    assert not speech.calls
    for _ in LINES:
        assert prewarm(SCOPE + ["--limit", "1", "--apply"], settings=state.settings, tts=speech) == 0
    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=speech) == 0
    assert speech.calls == [(line, "female-shaonv") for line in LINES]
    output = capsys.readouterr().out
    assert all(line not in output for line in LINES)

    class GenerationDone(Exception):
        pass

    sessions = state.session_factory
    scene = f"/app/sessions/{session_id}"
    with client.websocket_connect(PREFIX + "/devices/stream", headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send_json({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}})
        assert stream.receive_json()["payload"]["status"] == "idle"
        data(send(client, "POST", scene + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert stream.receive_json()["payload"]["status"] == "starting"
        subscription = worker.claim_source(sessions)
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        assert stream.receive_json()["payload"]["status"] == "active"
        data(send(client, "POST", scene + "/controls", android, {
            "action": "narration_on", "expected_generation": subscription.generation,
        }))

        for number, line in enumerate(LINES, 1):
            job = next_generation(sessions)
            assert job.kind == "narration" and job.text == line
            jobs = iter([job])

            def claim_once(*_args):
                try:
                    return next(jobs)
                except StopIteration:
                    raise GenerationDone from None

            # Each run starts with an empty process-local cache.
            with monkeypatch.context() as patch:
                patch.setattr(worker, "claim_generation", claim_once)
                with pytest.raises(GenerationDone):
                    asyncio.run(worker.synthesize(sessions, speech, state.runtime_media, "narration"))
            playback = stream.receive_json()
            assert playback["type"] == "play" and playback["task_id"] == job.task_id
            audio_path = f"/devices/media/{job.task_id}?task_id={job.task_id}"
            response = send(client, "GET", audio_path, device)
            assert response.status_code == 200 and response.content == audio_at(20, number).wav
            assert hashlib.sha256(response.content).hexdigest() == playback["payload"]["sha256"]
            if number == 1:
                complete(stream, playback)

        assert len(speech.calls) == len(LINES)
        data(send(client, "POST", script + "/withdraw", android, etag=tag))
        assert stream.receive_json()["type"] == "cancel"
        assert send(client, "GET", audio_path, device).status_code == 404
        with sessions() as db:
            assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 0


def test_prewarm_narration_rejects_long_audio_and_shadow_only_rooms(real_source_client, capsys):
    from app.narration_audio import NarrationAudio
    from app.prewarm_narration import main as prewarm

    client = real_source_client
    android, _, session_id = provision(client)
    publish_script(client, android, session_id, LINES[:1])
    state = client.app.state
    speech = Speech(duration_ms=20001)
    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=speech) == 1
    counts = json.loads(capsys.readouterr().out)
    assert counts["failed"] == 1 and counts["stored"] == 0
    assert len(speech.calls) == 1
    with state.session_factory.begin() as db:
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 0
        db.scalar(select(RoomGrant).where(RoomGrant.room_key == ROOM_KEY)).allow_playback = False
    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=speech) == 2
    assert len(speech.calls) == 1


@pytest.mark.xfail(reason="房间授权管理已移除，需改用内部 revoke_room 触发")
def test_narration_preparation_drops_old_edition_and_room_revoke_purges_cache(real_source_client, capsys):
    from app.narration_audio import NarrationAudio
    from app.prewarm_narration import main as prewarm

    client = real_source_client
    android, _, session_id = provision(client)
    path, tag = publish_script(client, android, session_id, LINES[:1])
    state = client.app.state
    speech = Speech()
    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=speech) == 0
    capsys.readouterr()
    draft = send(client, "PATCH", path, android, {"interval_seconds": 61}, etag=tag)
    data(draft)
    with state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 1
    changed = send(client, "POST", path + "/publish", android, etag=draft.headers["ETag"])
    data(changed)
    with state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 0

    class RepublishDuringSynthesis(Speech):
        async def synthesize(self, text, voice_id):
            withdrawn = send(client, "POST", path + "/withdraw", android, etag=changed.headers["ETag"])
            data(withdrawn)
            data(send(client, "POST", path + "/publish", android, etag=withdrawn.headers["ETag"]))
            return await super().synthesize(text, voice_id)

    changing = RepublishDuringSynthesis()
    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=changing) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts["stale"] == 1 and counts["stored"] == 0 and len(changing.calls) == 1
    with state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 0

    assert prewarm(SCOPE + ["--apply"], settings=state.settings, tts=speech) == 0
    assert len(speech.calls) == 2
    assert provision_command(["room-revoke", *SCOPE, "--authorization-ref", "TEST-NARRATION-REVOKE"],
                             settings=state.settings) == 0
    with state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 0
