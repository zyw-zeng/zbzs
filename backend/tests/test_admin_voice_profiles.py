from app.adapters.minimax import MiniMaxTTS
from app.db import utc_now
from app.models import Entitlement, Membership, VoiceProfile, Workspace
from test_foundation import call, client, login, onboard
from test_runtime import data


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
    assert set(voice) == {"id", "provider_voice_id", "label", "enabled", "is_default"}
    assert voice == {**payload, "id": voice["id"], "enabled": True, "is_default": False}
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
    assert merchant_voice == {"id": voice["id"], "label": voice["label"]}
    assert voice["id"] not in call(client, "GET", "/voice-profiles", other).text
    assert data(call(client, "GET", "/settings", merchant))["voice_profile_id"] == default
    audit_response = call(client, "GET", f"/admin/users/{owner['id']}/audit", admin)
    entry, = [item for item in data(audit_response)["items"] if item["action"] == "operator_provision_voice"]
    assert entry["changes"]["voice_label"] == voice["label"]
    assert payload["provider_voice_id"] not in audit_response.text

    other_voice = data(call(client, "POST", other_path, admin, headers, json=payload), 201)
    assert other_voice["id"] != voice["id"]
