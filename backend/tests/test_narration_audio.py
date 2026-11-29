import io
import wave
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import func, select

from app.adapters.minimax import AUDIO_CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH, AudioResult
from app.db import utc_now
from app.models import Entitlement, RoomGrant, VoiceProfile, WorkspaceSettings
from app.narration_audio import NarrationAudio, NarrationAudioKey, read_narration_audio, store_narration_audio
from app.narration_models import NarrationScript, NarrationVersion
from app.narration_runtime import MAX_NARRATION_MS, publication_key
from test_runtime import data, send
from test_worker import provision, real_source_client, sample_audio


def narration_audio(duration_ms):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((AUDIO_CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * (duration_ms * SAMPLE_RATE // 1000 * AUDIO_CHANNELS * SAMPLE_WIDTH))
    return AudioResult(output.getvalue(), duration_ms)


def test_private_narration_audio_binds_published_line_and_commits_only_with_caller(real_source_client):
    client = real_source_client
    android, _, scene_id = provision(client)
    room_id = data(send(client, "GET", f"/app/sessions/{scene_id}", android))["room_id"]
    created = send(client, "POST", "/narration", android, {
        "room_id": room_id, "label": "测试讲解", "lines": ["商品方便收纳。", "商品重量见详情页。"], "interval_seconds": 30,
    })
    script_id = data(created, 201)["id"]
    data(send(client, "POST", f"/narration/{script_id}/publish", android, etag=created.headers["ETag"]))
    sessions = client.app.state.session_factory
    profile = "a" * 64
    audio = sample_audio()
    with sessions() as db:
        script = db.get(NarrationScript, script_id)
        version = db.scalars(select(NarrationVersion)).one()
        voice = db.get(VoiceProfile, db.get(WorkspaceSettings, script.workspace_id).voice_profile_id)
        key = NarrationAudioKey(script_id, script.workspace_id, publication_key((version, script.published_at)),
                                0, voice.id, voice.provider_voice_id, version.lines[0])
        second = replace(key, position=1, text=version.lines[1])
        assert store_narration_audio(db, key, profile, audio)
        assert read_narration_audio(db, key, profile) == audio
        db.rollback()

    with sessions.begin() as db:
        assert db.get(NarrationAudio, (script_id, 0)) is None
        assert not store_narration_audio(db, key, "bad-profile", audio)
        assert not store_narration_audio(db, key, profile, AudioResult(audio.wav[:-2], audio.duration_ms))
        assert not store_narration_audio(db, key, profile, narration_audio(MAX_NARRATION_MS + 1))
        limit_audio = narration_audio(MAX_NARRATION_MS)
        assert store_narration_audio(db, key, profile, limit_audio)
        assert store_narration_audio(db, second, profile, audio)
        assert read_narration_audio(db, key, profile) == limit_audio
        assert read_narration_audio(db, second, profile) == audio
        assert db.scalar(select(func.count()).select_from(NarrationAudio)) == 2
        for mismatch in (replace(key, workspace_id="other"), replace(key, publication="retired"),
                         replace(key, position=True), replace(key, position=30), replace(key, position=1),
                         replace(key, provider_voice_id="wrong"), replace(key, text=second.text)):
            assert read_narration_audio(db, mismatch, profile) is None
            assert not store_narration_audio(db, mismatch, profile, audio)

        cached = db.get(NarrationAudio, (script_id, 0))
        cached.wav = cached.wav[:-1] + bytes([cached.wav[-1] ^ 1])
        assert read_narration_audio(db, key, profile) is None
        assert store_narration_audio(db, key, profile, audio)

        script = db.get(NarrationScript, script_id)
        grant = db.scalars(select(RoomGrant)).one()
        entitlement = db.get(Entitlement, key.workspace_id)
        voice = db.get(VoiceProfile, key.voice_profile_id)
        settings = db.get(WorkspaceSettings, key.workspace_id)
        for row, field, denied in ((script, "published_revision", None),
                                   (script, "published_at", script.published_at + timedelta(seconds=1)),
                                   (grant, "allow_playback", False), (grant, "revoked_at", utc_now()),
                                   (entitlement, "valid_until", utc_now()), (entitlement, "disabled_at", utc_now()),
                                   (voice, "enabled", False), (settings, "voice_profile_id", None)):
            original = getattr(row, field)
            setattr(row, field, denied)
            assert read_narration_audio(db, key, profile) is None
            assert not store_narration_audio(db, key, profile, audio)
            setattr(row, field, original)
        assert read_narration_audio(db, key, profile) == audio
