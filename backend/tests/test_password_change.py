import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.db import utc_now
from app.models import AuthSession, IdempotencyRecord, Installation, Room, User, Workspace
from app.runtime_models import LiveSession, PlaybackTask
from app.security import ANDROID, opaque_digest
from test_device_transfer import acknowledge, connect, register, sync_usb, transfer_client
from test_foundation import call, client, login, onboard
from test_runtime import data, send


CHANGE = "/auth/change-password"


def test_merchant_password_change_revokes_credentials_and_keeps_installation(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, merchant = onboard(client, admin, "merchant-password")
    _, _, other = onboard(client, admin, "other-password")
    previous = merchant["initial_password"]
    replacement = "  only-the-merchant-knows  "
    web = login(client, merchant["username"], previous)
    android = login(client, merchant["username"], previous, "android")
    other_web = login(client, other["username"], other["initial_password"])
    installation_id, device = register(client, android["access_token"], "现有 Android")
    payload = {"current_password": previous, "new_password": replacement}

    assert call(client, "POST", CHANGE, json=payload).status_code == 401
    assert call(client, "POST", CHANGE, admin, json=payload).status_code == 403
    assert call(client, "POST", CHANGE, device, json=payload).status_code == 401
    wrong = call(client, "POST", CHANGE, web["access_token"], json={**payload, "current_password": "wrong password"})
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "current_password_incorrect"
    unchanged = call(client, "POST", CHANGE, web["access_token"], json={**payload, "new_password": previous})
    assert unchanged.status_code == 422 and unchanged.json()["error"]["code"] == "password_unchanged"
    malformed = call(client, "POST", CHANGE, web["access_token"], json={**payload, "new_password": " " * 12})
    assert malformed.status_code == 422
    assert previous not in wrong.text + unchanged.text + malformed.text
    assert call(client, "GET", "/me", web["access_token"]).status_code == 200

    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        before = db.get(User, merchant["id"]).credential_version
        idempotency_count = db.scalar(select(func.count()).select_from(IdempotencyRecord))
        previous_workspace = Workspace(name="历史工作区")
        db.add(previous_workspace)
        db.flush()
        historical_room = Room(workspace_id=previous_workspace.id, room_key="history", label="历史房间")
        historical_device = Installation(workspace_id=previous_workspace.id, user_id=merchant["id"],
                                         installation_id="historical-installation", label="历史设备")
        historical_auth = AuthSession(workspace_id=previous_workspace.id, user_id=merchant["id"], audience=ANDROID,
                                      credential_version=before, refresh_digest=opaque_digest("history-fixture-token"),
                                      expires_at=utc_now() + timedelta(hours=1))
        db.add_all((historical_room, historical_device, historical_auth))
        db.flush()
        previous_scene = LiveSession(id="historical-draft", workspace_id=previous_workspace.id, room_id=historical_room.id,
                                     device_id=historical_device.id, room_label=historical_room.label, platform_room_key="history",
                                     user_id=merchant["id"], controller_session_id=historical_auth.id,
                                     mode="attended", status="ready", source="fixture", created_at=utc_now())
        db.add(previous_scene)
    changed = call(client, "POST", CHANGE, web["access_token"], {"Idempotency-Key": "never-log-passwords"}, json=payload)
    assert data(changed) == {"password_changed": True}
    assert changed.headers["Cache-Control"] == "private, no-store"
    assert previous not in changed.text and replacement not in changed.text
    for session in (web, android):
        assert call(client, "GET", "/me", session["access_token"]).status_code == 401
        assert call(client, "POST", "/auth/refresh", json={"refresh_token": session["refresh_token"]}).status_code == 401
    assert call(client, "POST", CHANGE, web["access_token"], json=payload).status_code == 401
    assert call(client, "GET", "/me", other_web["access_token"]).status_code == 200
    for unsuccessful in (previous, replacement.strip()):
        assert call(client, "POST", "/auth/login", json={
            "username": merchant["username"], "password": unsuccessful, "client": "web",
        }).status_code == 401

    with sessions() as db:
        user = db.get(User, merchant["id"])
        assert user.credential_version == before + 1 and user.password_hash.startswith("$argon2id$")
        assert db.scalar(select(func.count()).select_from(IdempotencyRecord)) == idempotency_count
        revoked = db.scalars(select(AuthSession).where(AuthSession.user_id == user.id)).all()
        assert len(revoked) == 3 and all(session.revoked_at for session in revoked)
        historical = db.get(LiveSession, "historical-draft")
        assert (historical.status, historical.status_reason_code) == ("ended", "password_changed")
        assert db.get(Installation, installation_id).revoked_at is None

    audit = data(call(client, "GET", f"/admin/users/{merchant['id']}/audit", admin))["items"]
    entry, = (item for item in audit if item["action"] == "password_changed")
    assert entry["actor"] == merchant["username"]
    serialized = json.dumps(entry)
    assert all(secret not in serialized for secret in (previous, replacement, "never-log-passwords"))
    new_android = login(client, merchant["username"], replacement, "android")["access_token"]
    new_device = data(send(client, "POST", f"/app/installations/{installation_id}/token", new_android))["device_token"]
    assert new_device != device
    with connect(client, new_device) as stream:
        assert sync_usb(stream, hello=True)["payload"]["status"] == "idle"


def test_android_password_change_revokes_active_device_playback(transfer_client):
    client = transfer_client
    admin = login(client, "platform-admin", "local-transfer-admin-only")["access_token"]
    _, _, merchant = onboard(client, admin, "active-password")
    previous = merchant["initial_password"]
    new_password = "test-local-replacement-password"
    android = login(client, merchant["username"], previous, "android")["access_token"]
    installation_id, device = register(client, android, "正在播报 Android")
    room = data(send(client, "POST", "/rooms", android, {"room_key": "demo-room", "label": "改密联调"}), 201)
    question = "现货吗"
    faq = send(client, "POST", "/faq", android, {
        "room_id": room["id"], "question": question, "answer": "有现货。",
    })
    faq_id = data(faq, 201)["id"]
    data(send(client, "POST", f"/faq/{faq_id}/publish", android, etag=faq.headers["ETag"]))
    scene = data(send(client, "POST", "/app/sessions", android, {
        "room_id": room["id"], "device_id": installation_id, "mode": "attended",
    }), 201)
    path = f"/app/sessions/{scene['id']}"
    with connect(client, device) as stream:
        assert sync_usb(stream, hello=True)["payload"]["status"] == "idle"
        started = data(send(client, "POST", path + "/controls", android, {
            "action": "start", "expected_generation": 0,
        }), 202)
        assert stream.receive_json()["payload"]["status"] == "active"
        event = data(send(client, "POST", path + "/fixture-comments", android, {"text": question}))
        play = stream.receive_json()
        task_id = event["task_id"]
        assert play["type"] == "play" and play["task_id"] == task_id
        media_path = f"/devices/media/{task_id}?task_id={task_id}"
        assert send(client, "GET", media_path, device).status_code == 200
        acknowledge(stream, play, "accepted", "playing")
        assert sync_usb(stream)["type"] == "lease"

        wrong = call(client, "POST", CHANGE, android, json={
            "current_password": "wrong-current-password", "new_password": new_password,
        })
        assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "current_password_incorrect"
        running = data(send(client, "GET", path, android))
        assert (running["status"], running["generation"]) == ("active", started["generation"])
        lease = sync_usb(stream)
        assert (lease["type"], lease["lease_id"]) == ("lease", play["lease_id"])
        assert send(client, "GET", media_path, device).status_code == 200

        assert data(call(client, "POST", CHANGE, android, json={
            "current_password": previous, "new_password": new_password,
        })) == {"password_changed": True}
        with pytest.raises(WebSocketDisconnect) as closed:
            stream.receive_json()
        assert closed.value.code == 4401
        assert send(client, "GET", media_path, device).status_code == 401

    with client.app.state.session_factory() as db:
        row = db.get(LiveSession, scene["id"])
        assert (row.status, row.status_reason_code, row.generation, row.lease_id) == (
            "stopping", "password_changed", started["generation"] + 1, None,
        )
        assert db.get(PlaybackTask, task_id).status == "stopped"
