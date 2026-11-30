from sqlalchemy import event, select

from app.adapters.minimax import MiniMaxTTS
from app.db import utc_now
from app.models import RoomGrant, VoiceProfile, WorkspaceSettings
from app.prewarm_faq import main as prewarm_faq
from app.prewarm_narration import main as prewarm_narration
from app.provision import main as provision
from test_runtime import data, login, send
from test_worker import ROOM_KEY, real_source_client, sample_audio


class LocalSpeech:
    configured = True

    def __init__(self):
        self.cache_profile = MiniMaxTTS.from_env().cache_profile

    async def synthesize(self, _text, _voice_id):
        return sample_audio()


def open_room(client, admin, username):
    merchant = data(send(client, "POST", "/admin/users", admin, {
        "username": username, "workspace_name": "开播准备", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, username, merchant["initial_password"], "web")
    android = login(client, username, merchant["initial_password"], "android")
    room = data(send(client, "POST", "/rooms", web, {"room_key": ROOM_KEY, "label": "验收房间"}), 201)
    return merchant, web, android, room["id"]


def audio_readiness(path, client, token):
    reply = send(client, "GET", path, token)
    result = data(reply)
    assert {"private", "no-store"} <= {directive.strip() for directive in reply.headers["Cache-Control"].split(",")}
    assert result["as_of"].endswith("Z") or result["as_of"].endswith("+00:00")
    assert set(result) == {"room_id", "as_of", "status", "voice_label", "voice_provider", "voice_model",
                           "faq", "narration", "preparation"}
    for group in ("faq", "narration"):
        assert set(result[group]) == {"published", "prepared"}
    return result


def test_room_reports_current_prepared_audio_without_sending_or_loading_wav(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    username = "readiness-owner"
    owner, web, android, room = open_room(client, admin, username)
    path = f"/rooms/{room}/audio-readiness"
    state = client.app.state
    scope = ["--actor", "platform-admin", "--workspace", username]
    prepare = [*scope, "--room-key", ROOM_KEY, "--apply"]

    async def unexpected_synthesis(*_args):
        raise AssertionError("准备进度查询应只使用本机元数据")

    monkeypatch.setattr(MiniMaxTTS, "synthesize", unexpected_synthesis)

    def counts(token=web, *, faq=(0, 0), narration=(0, 0), voice="标准女声"):
        result = audio_readiness(path, client, token)
        assert (result["room_id"], result["status"], result["voice_label"]) == (room, "available", voice)
        for field, (published, prepared) in (("faq", faq), ("narration", narration)):
            assert result[field] == {"published": published, "prepared": prepared}

    counts()
    saved = send(client, "POST", "/faq", web, {"room_id": room, "question": "是否能折叠", "answer": "可折叠。"})
    faq = f"/faq/{data(saved, 201)['id']}"
    data(send(client, "POST", "/faq", web, {"room_id": room, "question": "仅草稿", "answer": "未发布。"}), 201)
    published = send(client, "POST", faq + "/publish", web, etag=saved.headers["ETag"])
    data(published)
    script = send(client, "POST", "/narration", android, {
        "room_id": room, "label": "开场讲解", "lines": ["欢迎来到直播间。", "可以折叠收纳。"], "interval_seconds": 60,
    })
    narration = f"/narration/{data(script, 201)['id']}"
    narration_published = send(client, "POST", narration + "/publish", android, etag=script.headers["ETag"])
    data(narration_published)
    counts(faq=(1, 0), narration=(2, 0))

    speech = LocalSpeech()
    assert prewarm_faq(prepare, settings=state.settings, tts=speech) == 0
    assert prewarm_narration([*prepare, "--limit", "1"], settings=state.settings, tts=speech) == 0
    counts(android, faq=(1, 1), narration=(2, 1))
    assert prewarm_narration(prepare, settings=state.settings, tts=speech) == 0

    statements = []

    def record_statement(_conn, _cursor, statement, *_args):
        statements.append(statement.lower())

    event.listen(state.engine, "before_cursor_execute", record_statement)
    try:
        counts(faq=(1, 1), narration=(2, 2))
    finally:
        event.remove(state.engine, "before_cursor_execute", record_statement)
    assert statements
    assert all("faq_audio.wav" not in statement and "narration_audio.wav" not in statement for statement in statements)

    voice_list = f"/admin/users/{owner['id']}/voice-profiles"
    original, = data(send(client, "GET", voice_list, admin))["items"]
    voice_path = f"{voice_list}/{original['id']}"
    disabled = data(send(client, "PATCH", voice_path, admin,
                         {"enabled": False, "reason": "验证已准备的音频暂停使用"}, etag=original["etag"]))
    assert audio_readiness(path, client, web)["status"] == "voice_unavailable"
    data(send(client, "PATCH", voice_path, admin, {"enabled": True, "reason": "试点音色获准恢复"},
              etag=disabled["etag"]))
    settings = send(client, "GET", "/settings", web)
    assert data(settings)["voice_profile_id"] is None
    data(send(client, "PATCH", "/settings", web, {"voice_profile_id": original["id"]}, etag=settings.headers["ETag"]))
    counts(faq=(1, 0), narration=(2, 0))
    assert prewarm_faq(prepare, settings=state.settings, tts=speech) == 0
    assert prewarm_narration(prepare, settings=state.settings, tts=speech) == 0
    counts(faq=(1, 1), narration=(2, 2))

    faq_edit = send(client, "PATCH", faq, web, {"answer": "折叠后收纳。"}, etag=published.headers["ETag"])
    data(faq_edit)
    narration_edit = send(client, "PATCH", narration, android, {"interval_seconds": 30},
                          etag=narration_published.headers["ETag"])
    data(narration_edit)
    counts(faq=(1, 1), narration=(2, 2))
    with monkeypatch.context() as other_model:
        other_model.setenv("ZBZS_MINIMAX_MODEL", "other-local-test-model")
        counts(faq=(1, 0), narration=(2, 0))
    counts(faq=(1, 1), narration=(2, 2))

    assert provision(["voice", *scope, "--provider-voice-id", "other-test-voice", "--label", "第二音色"],
                     settings=state.settings) == 0
    voices = data(send(client, "GET", "/voice-profiles", web))["items"]
    other_voice = next(voice["id"] for voice in voices if voice["label"] == "第二音色")
    settings = send(client, "GET", "/settings", web)
    data(send(client, "PATCH", "/settings", web, {"voice_profile_id": other_voice}, etag=settings.headers["ETag"]))
    counts(faq=(1, 0), narration=(2, 0), voice="第二音色")
    assert prewarm_faq(prepare, settings=state.settings, tts=speech) == 0
    assert prewarm_narration(prepare, settings=state.settings, tts=speech) == 0
    counts(faq=(1, 1), narration=(2, 2), voice="第二音色")

    data(send(client, "POST", faq + "/publish", web, etag=faq_edit.headers["ETag"]))
    data(send(client, "POST", narration + "/withdraw", android, etag=narration_edit.headers["ETag"]))
    counts(faq=(1, 0), narration=(0, 0), voice="第二音色")
    with state.session_factory.begin() as db:
        selection = db.get(WorkspaceSettings, owner["workspace_id"])
        db.get(VoiceProfile, selection.voice_profile_id).enabled = False
    assert audio_readiness(path, client, web)["status"] == "voice_unavailable"


def test_audio_readiness_respects_room_and_workspace_scope(real_source_client):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room = open_room(client, admin, "room-readiness-owner")
    _, other_web, _, _ = open_room(client, admin, "another-readiness-user")
    path = f"/rooms/{room}/audio-readiness"
    assert send(client, "GET", path).status_code == 401
    assert send(client, "GET", path, admin).status_code == 403
    assert send(client, "GET", path, other_web).status_code == 404
    assert send(client, "GET", "/rooms/unknown-room/audio-readiness", web).status_code == 404

    sessions = client.app.state.session_factory
    for field, value in (("allow_playback", False), ("valid_until", utc_now()), ("revoked_at", utc_now())):
        with sessions.begin() as db:
            grant = db.scalars(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"])).one()
            old = getattr(grant, field)
            setattr(grant, field, value)
        result = audio_readiness(path, client, android)
        assert result["status"] == "playback_not_authorized" and result["voice_label"] is None
        assert result["faq"] == result["narration"] == {"published": 0, "prepared": 0}
        with sessions.begin() as db:
            setattr(db.get(RoomGrant, grant.id), field, old)
