from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from app import accounts, security
from app.config import Settings
from app.main import create_app


PREFIX = "/api/v1/live"


@pytest.fixture
def client():
    settings = Settings(
        database_url="sqlite+pysqlite://",
        signing_key="test-signing-key-at-least-thirty-two-bytes",
        bootstrap_admin_username="test_admin",
        bootstrap_admin_password="Test-only-pass-123",
        dev_mode=True,
        demo_grants=True,
    )
    with TestClient(create_app(settings)) as instance:
        yield instance


def call(client, method, path, token=None, headers=None, **kwargs):
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.request(method, PREFIX + path, headers=headers, **kwargs)


def login(client, username, password, audience="web"):
    response = call(client, "POST", "/auth/login", json={
        "username": username, "password": password, "client": audience,
    })
    assert response.status_code == 200, response.text
    return response.json()["data"]


def onboard(client, admin, name):
    body = {
        "username": name, "workspace_name": f"{name} shop",
        "valid_until": str(date.today() + timedelta(days=45)),
    }
    headers = {"Idempotency-Key": f"new-{name}"}
    response = call(client, "POST", "/admin/users", admin, headers, json=body)
    assert response.status_code == 201, response.text
    return body, headers, response.json()["data"]


def test_account_password_is_returned_once_and_reset_invalidates_all_sessions(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    body, headers, user = onboard(client, admin, "shop_a")
    replay = call(client, "POST", "/admin/users", admin, headers, json=body)
    assert replay.json()["data"]["id"] == user["id"]
    assert "initial_password" not in replay.json()["data"]
    assert call(client, "POST", "/admin/users", admin, headers,
                json={**body, "workspace_name": "different"}).status_code == 409

    web = login(client, "shop_a", user["initial_password"])
    android = login(client, "shop_a", user["initial_password"], "android")
    assert call(client, "GET", "/admin/users", web["access_token"]).status_code == 403
    assert call(client, "POST", "/app/installations", web["access_token"],
                {"Idempotency-Key": "web-install"}, json={"installation_id": "unit-1", "label": "Android"}).status_code == 401

    reset = call(client, "POST", f"/admin/users/{user['id']}/reset-password", admin,
                 {"Idempotency-Key": "reset-a"}, json={"reason": "试点换机"})
    assert reset.status_code == 200
    assert call(client, "GET", "/me", web["access_token"]).status_code == 401
    assert call(client, "POST", "/auth/refresh", json={"refresh_token": android["refresh_token"]}).status_code == 401
    assert login(client, "shop_a", reset.json()["data"]["initial_password"], "android")["user"]["id"] == user["id"]


def test_shared_settings_and_faq_require_current_versions(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, user = onboard(client, admin, "shop_b")
    web = login(client, "shop_b", user["initial_password"])["access_token"]
    android = login(client, "shop_b", user["initial_password"], "android")["access_token"]
    room_response = call(client, "POST", "/rooms", web, {"Idempotency-Key": "add-demo"},
                         json={"room_key": "demo-room", "label": "试点房间"})
    assert room_response.status_code == 201, room_response.text
    room_id = room_response.json()["data"]["id"]
    first = call(client, "GET", "/settings", web)
    edited = call(client, "PATCH", "/settings", web, {"If-Match": first.headers["etag"]}, json={"default_room_id": room_id})
    assert edited.status_code == 200
    assert call(client, "GET", "/settings", android).json()["data"]["default_room_id"] == room_id
    assert call(client, "PATCH", "/settings", android, {"If-Match": first.headers["etag"]},
                json={"default_room_id": None}).status_code == 412

    faq = call(client, "POST", "/faq", web, {"Idempotency-Key": "add-faq"},
               json={"room_id": room_id, "question": "能折叠吗", "answer": "可以折叠"})
    assert faq.status_code == 201, faq.text
    path = f"/faq/{faq.json()['data']['id']}"
    assert call(client, "POST", path + "/publish", web, {"Idempotency-Key": "publish-faq"}).status_code == 428
    published = call(client, "POST", path + "/publish", android,
                     {"Idempotency-Key": "publish-faq-2", "If-Match": faq.headers["etag"]})
    assert published.status_code == 200, published.text
    assert published.json()["data"]["published_revision"] == faq.json()["data"]["draft_revision"]


def test_foreign_room_and_device_are_inaccessible_before_lease(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, user_a = onboard(client, admin, "shop_c")
    _, _, user_b = onboard(client, admin, "shop_d")
    android_a = login(client, "shop_c", user_a["initial_password"], "android")["access_token"]
    android_b = login(client, "shop_d", user_b["initial_password"], "android")["access_token"]
    install = call(client, "POST", "/app/installations", android_a,
                   {"Idempotency-Key": "install-a"}, json={"installation_id": "device-local-01", "label": "手机"})
    assert install.status_code == 201, install.text
    path = f"/app/installations/{install.json()['data']['id']}/token"
    assert call(client, "POST", path, android_b).status_code == 404
    assert call(client, "POST", path, android_a).json()["data"]["device_token"]
    assert call(client, "POST", "/rooms", android_a, {"Idempotency-Key": "ungranted"},
                json={"room_key": "no-grant", "label": "未知房间"}).status_code == 403
    room = call(client, "POST", "/rooms", android_a, {"Idempotency-Key": "owned-room"},
                json={"room_key": "demo-room", "label": "只属于 A"}).json()["data"]
    other_settings = call(client, "GET", "/settings", android_b)
    assert call(client, "PATCH", "/settings", android_b, {"If-Match": other_settings.headers["ETag"]},
                json={"default_room_id": room["id"]}).status_code == 404
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_renewing_expired_entitlement_does_not_resurrect_old_tokens(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, user = onboard(client, admin, "shop_e")
    merchant = login(client, "shop_e", user["initial_password"])
    today = datetime.now(accounts.SHANGHAI).date()
    path = f"/admin/users/{user['id']}"
    assert call(client, "PATCH", path, admin, json={"valid_until": str(today)}).status_code == 200

    past_cutoff = datetime.combine(today + timedelta(days=1), time(0, 0, 1), accounts.SHANGHAI).astimezone(UTC)
    monkeypatch.setattr(accounts, "utc_now", lambda: past_cutoff)
    monkeypatch.setattr(security, "utc_now", lambda: past_cutoff)
    assert call(client, "PATCH", path, admin, json={"valid_until": str(today + timedelta(days=45))}).status_code == 200
    access_status = call(client, "GET", "/me", merchant["access_token"]).status_code
    refresh_status = call(client, "POST", "/auth/refresh", json={"refresh_token": merchant["refresh_token"]}).status_code
    assert (access_status, refresh_status) == (401, 401)


def test_disable_and_reactivate_preserve_account_but_revoke_sessions(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    body, _, user = onboard(client, admin, "shop_f")
    merchant = login(client, "shop_f", user["initial_password"])
    path = f"/admin/users/{user['id']}"
    disabled = call(client, "POST", path + "/disable", admin,
                    {"Idempotency-Key": "disable-f"}, json={"reason": "试点结束"})
    assert disabled.status_code == 200 and disabled.json()["data"]["status"] == "disabled"
    matches = call(client, "GET", "/admin/users", admin, params={"status": "disabled", "expiry_to": body["valid_until"]})
    assert [row["id"] for row in matches.json()["data"]["items"]] == [user["id"]]
    active = call(client, "POST", path + "/reactivate", admin,
                  {"Idempotency-Key": "reactivate-f"}, json={"reason": "重新试点"})
    assert active.json()["data"]["status"] == "active"
    assert call(client, "GET", "/me", merchant["access_token"]).status_code == 401
    assert login(client, "shop_f", user["initial_password"])["user"]["id"] == user["id"]
    actions = call(client, "GET", path + "/audit", admin).json()["data"]["items"]
    assert [row["action"] for row in actions] == ["reactivate", "disable", "create_user"]
