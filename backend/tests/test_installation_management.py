from datetime import timedelta

from sqlalchemy import select

from app import merchant
from app.db import iso, utc_now
from app.models import AuditEvent, Installation
from app.runtime_models import DeviceSignal
from test_foundation import call, client, login, onboard


PATH = "/app/installations"


def data(response, code=200):
    assert response.status_code == code, response.text
    return response.json()["data"]


def register(client, android, key):
    return call(client, "POST", PATH, android, {"Idempotency-Key": "register-" + key},
                json={"installation_id": key, "label": "联调 Android"})


def test_merchant_lists_only_own_current_devices_and_revokes_once(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, owner = onboard(client, admin, "device_management")
    _, _, other = onboard(client, admin, "device_other")
    web = login(client, owner["username"], owner["initial_password"])["access_token"]
    android = login(client, owner["username"], owner["initial_password"], "android")["access_token"]
    other_web = login(client, other["username"], other["initial_password"])["access_token"]
    target = data(register(client, android, "private-local-target"), 201)
    peer = data(register(client, android, "private-local-peer"), 201)
    future = data(register(client, android, "private-local-future"), 201)
    target_token = data(call(client, "POST", f"{PATH}/{target['id']}/token", android))["device_token"]
    peer_token = data(call(client, "POST", f"{PATH}/{peer['id']}/token", android))["device_token"]

    now = utc_now()
    monkeypatch.setattr(merchant, "utc_now", lambda: now)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        for index, (device, signal_age) in enumerate(((target, 1), (peer, 4), (future, -1)), 1):
            row = db.get(Installation, device["id"])
            row.created_at = now - timedelta(minutes=index)
            db.add(DeviceSignal(device_id=row.id, workspace_id=row.workspace_id,
                                connection_id=f"private-connection-{index}", seen_at=now - timedelta(seconds=signal_age),
                                usb_ready=True, route="private-route"))
        same_workspace_other_user = Installation(workspace_id=owner["workspace_id"], user_id=other["id"],
                                                 installation_id="private-local-foreign-user", label="其他成员")
        other_workspace_same_user = Installation(workspace_id=other["workspace_id"], user_id=owner["id"],
                                                 installation_id="private-local-foreign-workspace", label="其他工作区")
        db.add_all([same_workspace_other_user, other_workspace_same_user])
        db.flush()
        same_workspace_id, other_workspace_id = same_workspace_other_user.id, other_workspace_same_user.id

    page = data(call(client, "GET", PATH, web, params={"limit": 1}))
    expected_target = {"id": target["id"], "label": target["label"], "created_at": iso(now - timedelta(minutes=1)),
                       "revoked_at": None, "status": "online", "usb_ready": True}
    assert page["items"] == [expected_target] and page["as_of"] == iso(now) and page["next_cursor"]
    rest = data(call(client, "GET", PATH, android, params={"cursor": page["next_cursor"], "limit": 2}))
    assert [item["id"] for item in rest["items"]] == [peer["id"], future["id"]] and rest["next_cursor"] is None
    assert all(item["status"] == "offline" and not item["usb_ready"] for item in rest["items"])
    assert data(call(client, "GET", PATH, other_web))["items"] == []
    assert call(client, "GET", PATH).status_code == 401
    assert call(client, "GET", PATH, admin).status_code == 403
    assert call(client, "GET", PATH, target_token).status_code == 401

    revoke = f"{PATH}/{target['id']}/revoke"
    reason = {"reason": "更换旧手机"}
    headers = {"Idempotency-Key": "revoke-device"}
    assert call(client, "POST", revoke, web, json=reason).status_code == 428
    assert call(client, "POST", revoke, web, headers, json={"reason": "   "}).status_code == 422
    assert call(client, "POST", revoke, other_web, headers, json=reason).status_code == 404
    for foreign in (same_workspace_id, other_workspace_id):
        assert call(client, "POST", f"{PATH}/{foreign}/revoke", web, headers, json=reason).status_code == 404

    expected_revoked = {**expected_target, "revoked_at": iso(now), "status": "revoked", "usb_ready": False}
    response = call(client, "POST", revoke, web, headers, json=reason)
    assert data(response) == expected_revoked and response.headers["Cache-Control"] == "no-store"
    replay = call(client, "POST", revoke, web, headers, json=reason)
    assert data(replay) == expected_revoked and replay.headers["Idempotency-Replayed"] == "true"
    assert call(client, "POST", revoke, web, headers, json={"reason": "其他原因"}).status_code == 409
    assert data(call(client, "POST", revoke, android, {"Idempotency-Key": "again"}, json=reason)) == expected_revoked
    assert data(call(client, "GET", PATH, android))["items"][0] == expected_revoked

    for result in (register(client, android, "private-local-target"), call(client, "POST", f"{PATH}/{target['id']}/token", android)):
        assert result.status_code == 403 and result.json()["error"]["code"] == "installation_revoked"
    assert call(client, "GET", "/devices/media/missing?task_id=missing", target_token).status_code == 401
    assert call(client, "GET", "/devices/media/missing?task_id=missing", peer_token).status_code == 404
    assert call(client, "GET", "/me", android).status_code == 200
    assert call(client, "GET", "/me", web).status_code == 200

    room = data(call(client, "POST", "/rooms", web, {"Idempotency-Key": "device-test-room"},
                     json={"room_key": "demo-room", "label": "联调直播间"}), 201)
    for key, device_id, status in (("retired-device", target["id"], 403), ("foreign-device", same_workspace_id, 404),
                                   ("new-device", peer["id"], 201)):
        result = call(client, "POST", "/app/sessions", android, {"Idempotency-Key": key},
                      json={"room_id": room["id"], "device_id": device_id})
        assert result.status_code == status, result.text
        if status == 403:
            assert result.json()["error"]["code"] == "installation_revoked"

    with sessions() as db:
        assert db.get(Installation, target["id"]).credential_version == 2
        assert db.get(Installation, peer["id"]).credential_version == 1
        audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "merchant_revoke_installation")).one()
        assert audit.actor_id == audit.target_id == owner["id"] and audit.workspace_id == owner["workspace_id"]
        assert audit.reason == reason["reason"]
        assert audit.changes == {"installation_id": target["id"], "installation_label": target["label"]}
