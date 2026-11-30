from fastapi.testclient import TestClient

from app.adapters.douyinlive import DouyinLiveAdapter
from app.adapters.minimax import MiniMaxTTS
from app.config import Settings
from app.db import utc_now
from app.main import create_app
from app.models import Entitlement, Membership, VoiceProfile, Workspace
from app.schema import upgrade_database
from test_foundation import call, client, login, onboard
from test_runtime import data


def test_production_onboarding_requires_approved_default_voice(tmp_path, monkeypatch):
    for key, value in {
        "ZBZS_DOUYINLIVE_HTTP_URL": "http://127.0.0.1:9",
        "ZBZS_DOUYINLIVE_WS_URL": "ws://127.0.0.1:9",
        "ZBZS_DOUYINLIVE_API_KEY": "local-voice-onboarding-source-only",
        "ZBZS_DOUYINLIVE_TIMESTAMP_UNIT": "seconds",
        "ZBZS_DOUYINLIVE_TIMESTAMP_FIELD": "common.createTime",
        "ZBZS_MEDIA_DIR": str(tmp_path / "media"),
    }.items():
        monkeypatch.setenv(key, value)

    def unexpected_provider_call(*_args, **_kwargs):
        raise AssertionError("Voice provisioning and start readiness must not call a provider")

    monkeypatch.setattr(DouyinLiveAdapter, "probe", unexpected_provider_call)
    monkeypatch.setattr(MiniMaxTTS, "synthesize", unexpected_provider_call)
    app = create_app(Settings(
        database_url="sqlite+pysqlite:///" + (tmp_path / "source.sqlite3").as_posix(),
        signing_key="local-production-voice-onboarding-key",
        bootstrap_admin_username="test_admin",
        bootstrap_admin_password="Test-only-pass-123",
    ))
    upgrade_database(app.state.engine)
    with TestClient(app) as production:
        admin = login(production, "test_admin", "Test-only-pass-123")["access_token"]
        _, _, owner = onboard(production, admin, "production-voice-owner")
        web = login(production, owner["username"], owner["initial_password"])["access_token"]
        android = login(production, owner["username"], owner["initial_password"], "android")["access_token"]
        admin_path = f"/admin/users/{owner['id']}"
        voices = f"{admin_path}/voice-profiles"
        assert data(call(production, "GET", voices, admin))["items"] == []
        assert data(call(production, "GET", "/voice-profiles", web))["items"] == []

        settings = call(production, "GET", "/settings", web)
        assert data(settings)["voice_profile_id"] is None
        room_key = "100900001"
        data(call(production, "POST", f"{admin_path}/room-grants", admin, {"Idempotency-Key": "approved-room"},
                  json={"room_key": room_key, "authorization_ref": "approved-room-1",
                        "valid_until": "2099-12-31", "allow_playback": True}), 201)
        room = data(call(production, "POST", "/rooms", web, {"Idempotency-Key": "join-approved-room"},
                         json={"room_key": room_key, "label": "试点房间"}), 201)
        readiness = f"/app/rooms/{room['id']}/start-readiness?mode=attended"
        first = data(call(production, "GET", readiness, android))["checks"]
        assert first["room_authorization"] == "valid" and first["source"] == "configured"
        assert first["voice"] == "missing"

        voice = data(call(production, "POST", voices, admin, {"Idempotency-Key": "approved-voice"}, json={
            "provider_voice_id": "female-shaonv", "label": "已获准的标准女声",
        }), 201)
        assert voice["enabled"] and not voice["is_default"]
        assert data(call(production, "GET", "/settings", android)) == data(settings)
        assert data(call(production, "GET", readiness, android))["checks"]["voice"] == "missing"
        audit = data(call(production, "GET", f"{admin_path}/audit", admin))["items"]
        approval, = (entry for entry in audit if entry["action"] == "operator_provision_voice")
        assert approval["changes"]["voice_label"] == voice["label"]

        selected = data(call(production, "PATCH", "/settings", web, {"If-Match": settings.headers["ETag"]},
                             json={"voice_profile_id": voice["id"]}))
        assert selected["voice_profile_id"] == voice["id"]
        assert data(call(production, "GET", readiness, android))["checks"]["voice"] == "ready"


def test_admin_records_approved_voice_without_changing_default(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "voice-owner")
    _, _, outsider = onboard(client, admin, "voice-other")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]
    other = login(client, outsider["username"], outsider["initial_password"])["access_token"]
    path = f"/admin/users/{owner['id']}/voice-profiles"
    other_path = f"/admin/users/{outsider['id']}/voice-profiles"
    default = data(call(client, "GET", "/settings", merchant))["voice_profile_id"]

    def unexpected_supplier_call(*_args):
        raise AssertionError("recording an approved voice must not use the supplier")

    monkeypatch.setattr(MiniMaxTTS, "from_env", unexpected_supplier_call)
    payload = {"provider_voice_id": "approved-synthetic-voice", "label": "已核准的音色"}
    headers = {"Idempotency-Key": "approve-voice"}
    assert call(client, "GET", path).status_code == 401
    assert call(client, "GET", path, merchant).status_code == 403
    assert call(client, "POST", path, other, headers, json=payload).status_code == 403
    assert call(client, "POST", path, admin, json=payload).status_code == 428
    assert call(client, "POST", path, admin, headers, json={**payload, "workspace_id": outsider["workspace_id"]}).status_code == 422
    assert call(client, "POST", path, admin, headers, json={**payload, "provider_voice_id": "bad\nvalue"}).status_code == 422

    created = call(client, "POST", path, admin, headers, json=payload)
    voice = data(created, 201)
    assert voice == {**payload, "provider": "minimax", "model": None, "id": voice["id"], "enabled": True, "is_default": False,
                     "etag": f'"voice-profile-{voice["id"]}-1"'}
    assert created.headers["Cache-Control"] == "private, no-store"
    replay = call(client, "POST", path, admin, headers, json=payload)
    assert data(replay, 201) == voice and replay.headers["Idempotency-Replayed"] == "true"
    duplicate = call(client, "POST", path, admin, {"Idempotency-Key": "duplicate-voice"},
                     json={**payload, "label": "另一名称"})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "voice_profile_already_exists"

    with client.app.state.session_factory.begin() as db:
        current = db.get(Entitlement, owner["workspace_id"])
        history = Workspace(id="z-historical-voice-workspace", name="历史工作区")
        db.add(history)
        db.flush()
        db.add_all([
            Membership(workspace_id=history.id, user_id=owner["id"]),
            Entitlement(workspace_id=history.id, valid_until=current.valid_until, disabled_at=utc_now()),
            VoiceProfile(workspace_id=history.id, provider_voice_id="historical-fixture-voice", label="历史音色"),
        ])

    first_response = call(client, "GET", path, admin, params={"limit": 1})
    first = data(first_response)
    assert first_response.headers["Cache-Control"] == "private, no-store"
    second = data(call(client, "GET", path, admin, params={"limit": 1, "cursor": first["next_cursor"]}))
    listed = first["items"] + second["items"]
    assert second["next_cursor"] is None
    assert {row["id"] for row in listed} == {default, voice["id"]}
    assert next(row for row in listed if row["id"] == default)["is_default"] is True
    assert payload["provider_voice_id"] not in call(client, "GET", other_path, admin).text

    merchant_voice = next(item for item in data(call(client, "GET", "/voice-profiles", merchant))["items"]
                          if item["id"] == voice["id"])
    assert merchant_voice == {"id": voice["id"], "label": voice["label"], "provider": "minimax",
                              "provider_voice_id": voice["provider_voice_id"], "model": None}
    assert voice["id"] not in call(client, "GET", "/voice-profiles", other).text
    assert data(call(client, "GET", "/settings", merchant))["voice_profile_id"] == default
    audit_response = call(client, "GET", f"/admin/users/{owner['id']}/audit", admin)
    entry, = [item for item in data(audit_response)["items"] if item["action"] == "operator_provision_voice"]
    assert entry["changes"]["voice_label"] == voice["label"]
    assert payload["provider_voice_id"] not in audit_response.text

    other_voice = data(call(client, "POST", other_path, admin, headers, json=payload), 201)
    assert other_voice["id"] != voice["id"]


def test_admin_voice_availability_clears_default_and_requires_current_version(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "voice-state-owner")
    _, _, other = onboard(client, admin, "voice-state-other")
    merchant = login(client, owner["username"], owner["initial_password"])["access_token"]
    path = f"/admin/users/{owner['id']}/voice-profiles"
    voice, = data(call(client, "GET", path, admin))["items"]
    assert voice["provider_voice_id"] == "female-shaonv" and voice["enabled"] and voice["is_default"]
    endpoint = f"{path}/{voice['id']}"
    before = call(client, "GET", "/settings", merchant)
    disable = {"enabled": False, "reason": "试点音色授权到期"}
    headers = {"If-Match": voice["etag"], "Idempotency-Key": "disable-voice"}
    assert call(client, "PATCH", endpoint, merchant, headers, json=disable).status_code == 403
    assert call(client, "PATCH", endpoint, admin, {"Idempotency-Key": "no-version"}, json=disable).status_code == 428
    assert call(client, "PATCH", endpoint, admin, {"If-Match": voice["etag"]}, json=disable).status_code == 428
    assert call(client, "PATCH", endpoint, admin, headers, json={**disable, "reason": " "}).status_code == 422
    wrong_owner = f"/admin/users/{other['id']}/voice-profiles/{voice['id']}"
    assert call(client, "PATCH", wrong_owner, admin, headers, json=disable).status_code == 404

    disabled = data(call(client, "PATCH", endpoint, admin, headers, json=disable))
    assert not disabled["enabled"] and not disabled["is_default"] and disabled["etag"] != voice["etag"]
    replay = call(client, "PATCH", endpoint, admin, headers, json=disable)
    assert data(replay) == disabled and replay.headers["Idempotency-Replayed"] == "true"
    settings = call(client, "GET", "/settings", merchant)
    assert data(settings)["voice_profile_id"] is None
    assert data(settings)["revision"] == data(before)["revision"] + 1
    assert not data(call(client, "GET", "/voice-profiles", merchant))["items"]
    assert call(client, "PATCH", "/settings", merchant, {"If-Match": before.headers["ETag"]},
                json={"voice_profile_id": voice["id"]}).status_code == 412
    assert call(client, "PATCH", "/settings", merchant, {"If-Match": settings.headers["ETag"]},
                json={"voice_profile_id": voice["id"]}).status_code == 422

    enable = {"enabled": True, "reason": "已重新取得试点音色授权"}
    conflict = call(client, "PATCH", endpoint, admin, {**headers, "Idempotency-Key": "stale-voice"}, json=enable)
    assert conflict.status_code == 412 and conflict.json()["error"]["details"]["current"] == disabled
    restored = data(call(client, "PATCH", endpoint, admin, {
        "If-Match": disabled["etag"], "Idempotency-Key": "restore-voice",
    }, json=enable))
    assert restored["enabled"] and not restored["is_default"]
    assert restored["etag"] not in (voice["etag"], disabled["etag"])
    assert data(call(client, "GET", "/settings", merchant)) == data(settings)
    assert data(call(client, "GET", "/voice-profiles", merchant))["items"] == [{
        "id": voice["id"], "label": voice["label"], "provider": "minimax",
        "provider_voice_id": voice["provider_voice_id"], "model": None,
    }]
    events = data(call(client, "GET", f"/admin/users/{owner['id']}/audit", admin))["items"]
    changes = {event["action"]: event for event in events if event["action"] in {"operator_enable_voice", "operator_disable_voice"}}
    assert len(events) == 3  # Account creation and two real changes, including no replay audit.
    assert changes["operator_disable_voice"]["reason"] == disable["reason"]
    assert changes["operator_disable_voice"]["changes"]["default_cleared"] is True
    assert changes["operator_enable_voice"]["reason"] == enable["reason"]
