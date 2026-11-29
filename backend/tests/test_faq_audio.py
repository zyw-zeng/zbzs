from dataclasses import replace

from sqlalchemy import func, select

from app.adapters.minimax import AudioResult, MiniMaxTTS
from app.db import utc_now
from app.faq_audio import FaqAudio, FaqAudioKey, read_faq_audio, store_faq_audio
from app.models import Entitlement, Faq, FaqVersion, RoomGrant, VoiceProfile, WorkspaceSettings
from test_worker import provision, real_source_client, sample_audio


def test_minimax_cache_profile_matches_effective_speech_configuration_without_bearer():
    defaults = MiniMaxTTS("original-fixture-key")
    assert len(defaults.cache_profile) == 64
    assert defaults.cache_profile == MiniMaxTTS("rotated-fixture-key", timeout_seconds=2).cache_profile
    assert defaults.cache_profile == MiniMaxTTS(endpoint="https://API.MINIMAX.CN:443/v1/t2a_v2").cache_profile
    assert defaults.cache_profile != MiniMaxTTS(model="alternate-model").cache_profile
    assert defaults.cache_profile != MiniMaxTTS(endpoint="https://api.minimax.cn/v1/alternate").cache_profile


def test_private_faq_audio_rechecks_scope_integrity_and_uses_caller_transaction(real_source_client):
    client = real_source_client
    provision(client)
    sessions = client.app.state.session_factory
    sample = sample_audio()
    profile = "a" * 64
    with sessions() as db:
        faq = db.scalars(select(Faq)).one()
        version = db.scalars(select(FaqVersion)).one()
        voice = db.get(VoiceProfile, db.get(WorkspaceSettings, faq.workspace_id).voice_profile_id)
        key = FaqAudioKey(faq.id, faq.workspace_id, version.revision, faq.publication_epoch, voice.id,
                          voice.provider_voice_id, version.answer)
        assert read_faq_audio(db, key, profile) is None
        assert store_faq_audio(db, key, profile, sample)
        assert read_faq_audio(db, key, profile) == sample
        db.rollback()

    with sessions.begin() as db:
        assert db.get(FaqAudio, key.faq_id) is None
        assert not store_faq_audio(db, key, profile, AudioResult(sample.wav[:-2], sample.duration_ms))
        assert not store_faq_audio(db, key, profile, AudioResult(sample.wav, sample.duration_ms + 1))
        assert not store_faq_audio(db, key, "not-a-profile", sample)
        assert store_faq_audio(db, key, profile, sample)
        for foreign in (replace(key, workspace_id="wrong-workspace"), replace(key, revision=key.revision + 1),
                        replace(key, publication_epoch=key.publication_epoch + 1), replace(key, text=key.text + "。"),
                        replace(key, provider_voice_id="other-voice")):
            assert read_faq_audio(db, foreign, profile) is None
            assert not store_faq_audio(db, foreign, profile, sample)

        row = db.get(FaqAudio, key.faq_id)
        row.wav = row.wav[:-1] + bytes([row.wav[-1] ^ 1])
        assert read_faq_audio(db, key, profile) is None
        other_profile = "b" * 64
        assert store_faq_audio(db, key, other_profile, sample)
        assert db.scalar(select(func.count()).select_from(FaqAudio)) == 1
        assert read_faq_audio(db, key, profile) is None
        assert read_faq_audio(db, key, other_profile) == sample

        entitlement = db.get(Entitlement, key.workspace_id)
        grant = db.scalars(select(RoomGrant)).one()
        settings = db.get(WorkspaceSettings, key.workspace_id)
        voice = db.get(VoiceProfile, key.voice_profile_id)
        faq = db.get(Faq, key.faq_id)
        for row, field, denied in ((entitlement, "disabled_at", utc_now()), (entitlement, "valid_until", utc_now()),
                                   (grant, "allow_playback", False), (grant, "revoked_at", utc_now()),
                                   (settings, "voice_profile_id", None), (voice, "enabled", False),
                                   (faq, "published_revision", None), (faq, "publication_epoch", 1)):
            original = getattr(row, field)
            setattr(row, field, denied)
            assert read_faq_audio(db, key, other_profile) is None
            assert not store_faq_audio(db, key, other_profile, sample)
            setattr(row, field, original)
        assert read_faq_audio(db, key, other_profile) == sample
