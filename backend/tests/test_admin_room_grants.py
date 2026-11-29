from app.provision import main as provision
from test_operations import admin_token
from test_runtime import data, login, send
from test_worker import ROOM_KEY, real_source_client


NEW_ROOM = "100900001"


def merchant(client, admin, name):
    account = data(send(client, "POST", "/admin/users", admin, {
        "username": name, "workspace_name": name, "valid_until": "2099-12-31",
    }), 201)
    tokens = tuple(login(client, name, account["initial_password"], entry) for entry in ("web", "android"))
    return f"/admin/users/{account['id']}/room-grants", tokens


def error(response, status, code=None):
    assert response.status_code == status, response.text
    if code:
        assert response.json()["error"]["code"] == code


def test_platform_admin_grant_listing_and_merchant_access(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    path, (web, android) = merchant(client, admin, "grant-owner")
    other_path, (other, _) = merchant(client, admin, "grant-other")
    error(send(client, "GET", path), 401)
    error(send(client, "GET", path, web), 403)
    error(send(client, "GET", path, android), 401)
    error(send(client, "GET", "/admin/users/missing-user/room-grants", admin), 404)
    payload = {"room_key": NEW_ROOM, "authorization_ref": "APPROVAL-WEB-1", "valid_until": "2099-11-02"}
    error(send(client, "POST", path, web, payload), 403)
    for field, value in (("room_key", "https://example.invalid/room"),
                         ("authorization_ref", "https://example.invalid/private"), ("valid_until", "2000-01-01")):
        error(send(client, "POST", path, admin, {**payload, field: value}), 422)
    before = data(send(client, "GET", "/rooms/eligible", android))
    assert NEW_ROOM not in {item["room_key"] for item in before["items"]}

    response = send(client, "POST", path, admin, payload, key="create-room-grant")
    created = data(response, 201)
    assert "no-store" in response.headers["Cache-Control"]
    assert created["etag"] == response.headers["ETag"]
    assert created["room_key"] == NEW_ROOM and created["status"] == "active" and created["room_label"] is None
    assert created["valid_until"] == "2099-11-02T16:00:00Z" and created["revoked_at"] is None
    assert created["allow_playback"] is created["allow_model"] is False
    replay = send(client, "POST", path, admin, payload, key="create-room-grant")
    assert replay.headers["Idempotency-Replayed"] == "true" and data(replay, 201) == created
    assert replay.headers["ETag"] == created["etag"]
    error(send(client, "POST", path, admin, payload), 409)

    first = data(send(client, "GET", path + "?limit=1", admin))
    assert first == {"items": [created], "next_cursor": NEW_ROOM}
    second = data(send(client, "GET", f"{path}?limit=1&cursor={NEW_ROOM}", admin))
    assert [item["room_key"] for item in second["items"]] == [ROOM_KEY] and second["next_cursor"] is None
    assert [item["room_key"] for item in data(send(client, "GET", other_path, admin))["items"]] == [ROOM_KEY]
    assert data(send(client, "GET", f"{path}?room_key={NEW_ROOM}", admin)) == {"items": [created], "next_cursor": None}
    assert data(send(client, "GET", f"{other_path}?room_key={NEW_ROOM}", admin)) == {"items": [], "next_cursor": None}
    for token in (web, android):
        eligible = next(item for item in data(send(client, "GET", "/rooms/eligible", token))["items"] if item["room_key"] == NEW_ROOM)
        assert not eligible["allow_playback"]
    assert NEW_ROOM not in {item["room_key"] for item in data(send(client, "GET", "/rooms/eligible", other))["items"]}
    data(send(client, "POST", "/rooms", android, {"room_key": NEW_ROOM, "label": "已添加的直播间"}), 201)
    bound = data(send(client, "GET", path, admin))["items"][0]
    assert bound["room_label"] == "已添加的直播间" and bound["etag"] == created["etag"]
    records = data(send(client, "GET", path.rsplit("/", 1)[0] + "/audit", admin))["items"]
    grant_audit, = [row for row in records if row["action"] == "operator_provision_room"]
    assert grant_audit["actor"] == "platform-admin" and grant_audit["request_id"] == response.headers["x-request-id"]
    assert grant_audit["changes"]["authorization_ref"] == "APPROVAL-WEB-1"


def test_admin_room_grant_revoke_and_restore_require_current_version_and_new_approval(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    path, (web, _) = merchant(client, admin, "grant-lifecycle")
    other_path, _ = merchant(client, admin, "grant-isolation")
    details = {"valid_until": "2099-11-02", "allow_playback": True, "allow_model": True}
    create = {**details, "room_key": NEW_ROOM, "authorization_ref": "APPROVAL-WEB-START"}
    first = data(send(client, "POST", path, admin, create), 201)
    grant_path = f"{path}/{first['id']}"
    blocked = {**details, "authorization_ref": "APPROVAL-WEB-CHANGE", "allow_model": False}
    error(send(client, "PATCH", grant_path, admin, blocked), 428, "if_match_required")
    error(send(client, "PATCH", f"{other_path}/{first['id']}", admin, blocked, etag=first["etag"]), 404)

    assert provision(["room-grant", "--actor", "platform-admin", "--workspace", "grant-lifecycle",
                      "--room-key", NEW_ROOM, "--authorization-ref", "APPROVAL-CLI-RENEW", "--valid-until", "2099-11-02"],
                     settings=client.app.state.settings) == 0
    latest = data(send(client, "GET", path, admin))["items"][0]
    assert latest["id"] == first["id"] and latest["etag"] != first["etag"]
    stale = send(client, "PATCH", grant_path, admin, blocked, etag=first["etag"])
    error(stale, 412)
    assert stale.json()["error"]["details"]["current"] == latest

    changed_request = send(client, "PATCH", grant_path, admin, blocked, etag=latest["etag"], key="edit-room-grant")
    changed = data(changed_request)
    assert changed["etag"] != latest["etag"] and changed["etag"] == changed_request.headers["ETag"]
    assert changed["allow_playback"] and not changed["allow_model"]
    replay = send(client, "PATCH", grant_path, admin, blocked, etag=latest["etag"], key="edit-room-grant")
    assert replay.headers["Idempotency-Replayed"] == "true" and data(replay) == changed
    error(send(client, "PATCH", grant_path, admin, {**blocked, "authorization_ref": "APPROVAL-OTHER"},
               etag=latest["etag"], key="edit-room-grant"), 409, "idempotency_conflict")

    revoke = {"authorization_ref": "APPROVAL-WEB-STOP"}
    error(send(client, "POST", grant_path + "/revoke", admin, revoke, etag=latest["etag"]), 412)
    revoked = data(send(client, "POST", grant_path + "/revoke", admin, revoke, etag=changed["etag"]))
    assert revoked["status"] == "revoked" and revoked["revoked_at"] and revoked["etag"] != changed["etag"]
    assert data(send(client, "POST", grant_path + "/revoke", admin, revoke, etag=revoked["etag"])) == revoked
    assert NEW_ROOM not in {item["room_key"] for item in data(send(client, "GET", "/rooms/eligible", web))["items"]}

    restore = {"valid_until": details["valid_until"], "authorization_ref": "APPROVAL-WEB-FRESH"}
    error(send(client, "PATCH", grant_path, admin, restore, etag=revoked["etag"]), 409)
    error(send(client, "PATCH", grant_path, admin, {**restore, **revoke, "restore_revoked": True}, etag=revoked["etag"]), 409)
    restored = data(send(client, "PATCH", grant_path, admin, {**restore, "restore_revoked": True}, etag=revoked["etag"]))
    assert restored["status"] == "active" and restored["revoked_at"] is None and restored["etag"] != revoked["etag"]
    assert restored["id"] == first["id"] and not restored["allow_playback"] and not restored["allow_model"]
    records = data(send(client, "GET", path.rsplit("/", 1)[0] + "/audit", admin))["items"]
    assert {row["changes"].get("authorization_ref") for row in records if row["action"].startswith("operator_")} == {
        "APPROVAL-WEB-START", "APPROVAL-CLI-RENEW", "APPROVAL-WEB-CHANGE", "APPROVAL-WEB-STOP", "APPROVAL-WEB-FRESH",
    }
    assert sum(row["action"] == "operator_revoke_room" for row in records) == 1
