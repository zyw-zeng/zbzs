from datetime import UTC, date, datetime, time, timedelta

import jwt.api_jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import accounts, runtime_reports, security
from app.config import Settings
from app.main import create_app
from app.models import AuthSession, Entitlement, FaqVersion, Membership, Workspace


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


def grant_room(client, owner_id, room_key, *, allow_playback=True, allow_model=False,
               valid_until="2099-12-31", reference="test-grant"):
    """直接通过内部 provision_room 为商户授权直播间（替代已移除的管理端 room-grants 接口）。"""
    from app.models import User
    from app.room_grants import GrantChange, owner_workspace_id, provision_room
    with client.app.state.session_factory.begin() as db:
        workspace_id = owner_workspace_id(db, owner_id)
        actor_id = db.scalar(select(User.id).where(User.role == "platform_admin").limit(1))
        change = GrantChange(room_key, reference, valid_until=valid_until,
                             playback=allow_playback, allow_model=allow_model)
        return provision_room(db, change, workspace_id, actor_id=actor_id, owner_id=owner_id,
                              request_id="test-grant")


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


def test_admin_validity_update_requires_current_qualification_when_supplied(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    with client.app.state.session_factory() as db:
        accounts.bootstrap_admin(db, "other_admin", "Other-test-only-pass-123")
    other = login(client, "other_admin", "Other-test-only-pass-123")["access_token"]
    _, _, user = onboard(client, admin, "renewal_conflict")
    path = f"/admin/users/{user['id']}"
    original = call(client, "GET", path, admin).json()["data"]
    previous_version = original["qualification_version"]
    later = str(date.today() + timedelta(days=90))
    earlier = str(date.today() + timedelta(days=60))

    renewed = call(client, "PATCH", path, other, json={"valid_until": later,
                                                      "expected_qualification_version": previous_version})
    assert renewed.status_code == 200, renewed.text
    current = renewed.json()["data"]
    assert current["qualification_version"] > previous_version
    stale = call(client, "PATCH", path, admin, json={"valid_until": earlier,
                                                   "expected_qualification_version": previous_version})
    assert stale.status_code == 412
    failure = stale.json()["error"]
    assert failure["code"] == "qualification_version_conflict" and failure["details"]["current"] == current
    wrong_workspace = call(client, "PATCH", path, admin, json={"valid_until": earlier,
                           "expected_qualification_version": current["qualification_version"],
                           "expected_workspace_id": "former-workspace"})
    assert wrong_workspace.status_code == 412 and wrong_workspace.json()["error"]["details"]["current"] == current
    assert call(client, "GET", path, admin).json()["data"] == current
    audit_rows = call(client, "GET", path + "/audit", admin).json()["data"]["items"]
    assert [entry["actor"] for entry in audit_rows if entry["action"] == "change_validity"] == ["other_admin"]

    disabled = call(client, "POST", path + "/disable", other, {"Idempotency-Key": "disable-renewal"},
                    json={"reason": "scope check"}).json()["data"]
    assert disabled["qualification_version"] > current["qualification_version"]
    stale_after_disable = call(client, "PATCH", path, admin, json={"valid_until": earlier,
                                       "expected_qualification_version": current["qualification_version"]})
    assert stale_after_disable.status_code == 412
    restored = call(client, "POST", path + "/reactivate", other, {"Idempotency-Key": "reactivate-renewal"},
                    json={"reason": "scope check"}).json()["data"]
    assert restored["qualification_version"] > disabled["qualification_version"]
    unguarded = call(client, "PATCH", path, other, json={"valid_until": later})
    assert unguarded.status_code == 200 and unguarded.json()["data"]["valid_until"] == current["valid_until"]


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


def test_withdrawing_shared_faq_preserves_draft_and_fences_old_etag(client):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, account = onboard(client, admin, "shared_faq")
    _, _, other_account = onboard(client, admin, "foreign_faq")
    web = login(client, account["username"], account["initial_password"])["access_token"]
    android = login(client, account["username"], account["initial_password"], "android")["access_token"]
    other = login(client, other_account["username"], other_account["initial_password"])["access_token"]
    room = call(client, "POST", "/rooms", web, {"Idempotency-Key": "room"},
                json={"room_key": "demo-room", "label": "授权房间"}).json()["data"]
    faq = call(client, "POST", "/faq", web, {"Idempotency-Key": "faq"},
               json={"room_id": room["id"], "question": "怎样收纳？", "answer": "收纳时先折叠。"})
    path = f"/faq/{faq.json()['data']['id']}"

    def operate(action, actor, key, etag=None):
        headers = {"Idempotency-Key": key}
        if etag is not None:
            headers["If-Match"] = etag
        return call(client, "POST", f"{path}/{action}", actor, headers, json={})

    published = operate("publish", web, "publish", faq.headers["ETag"])
    assert published.status_code == 200, published.text
    before = published.headers["ETag"]
    assert operate("withdraw", android, "without-tag").status_code == 428
    assert operate("withdraw", other, "cross-tenant", before).status_code == 404
    assert operate("withdraw", android, "stale", faq.headers["ETag"]).status_code == 412

    withdrawn = operate("withdraw", android, "withdraw", before)
    assert withdrawn.status_code == 200, withdrawn.text
    saved = withdrawn.json()["data"]
    assert saved["published_revision"] is None and saved["published_at"] is None
    assert saved["answer"] == "收纳时先折叠。" and saved["draft_revision"] == 1
    next_tag = withdrawn.headers["ETag"]
    assert next_tag != before
    assert call(client, "GET", path, web).json()["data"] == saved
    assert call(client, "POST", f"{path}/withdraw", android, {"If-Match": next_tag}).status_code == 428
    repeated = operate("withdraw", android, "withdraw", before)
    assert repeated.headers["Idempotency-Replayed"] == "true" and repeated.headers["ETag"] == next_tag
    assert operate("withdraw", web, "already-withdrawn", next_tag).headers["ETag"] == next_tag

    republished = operate("publish", web, "same-draft", next_tag)
    assert republished.status_code == 200, republished.text
    assert republished.json()["data"]["published_revision"] == 1
    assert republished.headers["ETag"] != before
    assert operate("withdraw", android, "obsolete", before).status_code == 412
    with client.app.state.session_factory() as db:
        versions = db.scalars(select(FaqVersion).where(FaqVersion.faq_id == saved["id"])).all()
        assert [(row.revision, row.answer) for row in versions] == [(1, "收纳时先折叠。")]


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


@pytest.mark.parametrize("legacy_session_with_later_expiry", [False, True])
def test_renewing_expired_entitlement_does_not_resurrect_old_tokens(client, monkeypatch, legacy_session_with_later_expiry):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, user = onboard(client, admin, "shop_e")
    merchant = login(client, "shop_e", user["initial_password"])
    today = datetime.now(accounts.SHANGHAI).date()
    path = f"/admin/users/{user['id']}"
    assert call(client, "PATCH", path, admin, json={"valid_until": str(today)}).status_code == 200

    past_cutoff = datetime.combine(today + timedelta(days=1), time(0, 0, 1), accounts.SHANGHAI).astimezone(UTC)
    if legacy_session_with_later_expiry:
        with client.app.state.session_factory.begin() as db:
            legacy = db.scalar(select(AuthSession).where(
                AuthSession.refresh_digest == security.opaque_digest(merchant["refresh_token"]),
            ))
            legacy.refresh_deadline_at = None
            legacy.expires_at = past_cutoff + timedelta(hours=1)
    monkeypatch.setattr(accounts, "utc_now", lambda: past_cutoff)
    monkeypatch.setattr(security, "utc_now", lambda: past_cutoff)
    assert call(client, "PATCH", path, admin, json={"valid_until": str(today + timedelta(days=45))}).status_code == 200
    access_status = call(client, "GET", "/me", merchant["access_token"]).status_code
    refresh_status = call(client, "POST", "/auth/refresh", json={"refresh_token": merchant["refresh_token"]}).status_code
    assert (access_status, refresh_status) == (401, 401)


def test_renewing_active_entitlement_preserves_web_and_android_up_to_original_login_deadline(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, user = onboard(client, admin, "shop_early_renewal")
    now = datetime.now(UTC)
    current = now
    old_cutoff = now + timedelta(seconds=30)
    first_day = now.astimezone(accounts.SHANGHAI).date() + timedelta(days=2)
    first_renewed_cutoff = accounts.expiry_cutoff(first_day)
    login_deadline = now + timedelta(seconds=client.app.state.settings.refresh_seconds)

    class JwtClockMeta(type):
        def __instancecheck__(cls, value):
            return isinstance(value, datetime)

    class JwtClock(datetime, metaclass=JwtClockMeta):
        @classmethod
        def now(cls, tz=None):
            return current.astimezone(tz)

    monkeypatch.setattr(accounts, "utc_now", lambda: current)
    monkeypatch.setattr(security, "utc_now", lambda: current)
    monkeypatch.setattr(jwt.api_jwt, "datetime", JwtClock)
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        db.get(Entitlement, user["workspace_id"]).valid_until = old_cutoff

    logins = {audience: login(client, user["username"], user["initial_password"], audience)
              for audience in ("web", "android")}
    installation = call(client, "POST", "/app/installations", logins["android"]["access_token"],
                        {"Idempotency-Key": "renewing-device"},
                        json={"installation_id": "renewing-device", "label": "续期测试设备"})
    assert installation.status_code == 201, installation.text
    device_path = f"/app/installations/{installation.json()['data']['id']}/token"
    revoked = login(client, user["username"], user["initial_password"])
    assert call(client, "POST", "/auth/logout", revoked["access_token"]).status_code == 200
    legacy = login(client, user["username"], user["initial_password"])

    def stored(db, session):
        return db.scalar(select(AuthSession).where(AuthSession.refresh_digest == security.opaque_digest(session["refresh_token"])))

    with sessions.begin() as db:
        old = stored(db, legacy)
        old.refresh_deadline_at = None
        old_id = old.id
        revoked_id = stored(db, revoked).id
        ids = {audience: stored(db, session).id for audience, session in logins.items()}

    path = f"/admin/users/{user['id']}"
    assert call(client, "PATCH", path, admin, json={"valid_until": str(first_day)}).status_code == 200
    current = old_cutoff + timedelta(seconds=1)

    def refresh(session):
        return call(client, "POST", "/auth/refresh", json={"refresh_token": session["refresh_token"]})

    for audience, original in logins.items():
        assert call(client, "GET", "/me", original["access_token"]).status_code == 401
        response = refresh(original)
        assert response.status_code == 200, response.text
        logins[audience] = response.json()["data"]
        assert datetime.fromisoformat(logins[audience]["user"]["valid_until"]) == first_renewed_cutoff
        assert refresh(original).status_code == 401  # The old refresh secret was rotated.
    device = call(client, "POST", device_path, logins["android"]["access_token"])
    assert device.status_code == 200 and device.json()["data"]["device_token"]
    assert refresh(legacy).status_code == refresh(revoked).status_code == 401
    with sessions() as db:
        for audience, data in logins.items():
            session = stored(db, data)
            assert session.id == ids[audience]
            assert security.as_utc(session.expires_at) == first_renewed_cutoff
            assert security.as_utc(session.refresh_deadline_at) == login_deadline
        assert security.as_utc(db.get(AuthSession, old_id).expires_at) == old_cutoff
        assert security.as_utc(db.get(AuthSession, revoked_id).expires_at) == old_cutoff

    shorter_day = first_day - timedelta(days=1)
    assert call(client, "PATCH", path, admin, json={"valid_until": str(shorter_day)}).status_code == 200
    with sessions() as db:
        for session_id in ids.values():
            assert security.as_utc(db.get(AuthSession, session_id).expires_at) == accounts.expiry_cutoff(shorter_day)
    assert call(client, "PATCH", path, admin, json={"valid_until": str(first_day + timedelta(days=42))}).status_code == 200
    with sessions() as db:
        for session_id in ids.values():
            assert security.as_utc(db.get(AuthSession, session_id).expires_at) == login_deadline
    current = login_deadline
    for session in logins.values():
        assert refresh(session).status_code == 401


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


def test_admin_summary_counts_current_account_qualifications_in_beijing(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    users = {state: onboard(client, admin, f"shop_{state}")[2]
             for state in ("today", "due", "later", "expired", "disabled")}
    merchant = login(client, "shop_later", users["later"]["initial_password"])["access_token"]
    today = datetime.now(accounts.SHANGHAI).date()
    now = datetime.combine(today, time.min, accounts.SHANGHAI).astimezone(UTC)

    class ReportClock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    offsets = {"today": 0, "due": 14, "later": 15, "expired": -1, "disabled": -1}
    with client.app.state.session_factory.begin() as db:
        for state, user in users.items():
            entitlement = db.get(Entitlement, user["workspace_id"])
            entitlement.valid_until = accounts.expiry_cutoff(today + timedelta(days=offsets[state]))
            if state == "disabled":
                entitlement.disabled_at = now - timedelta(seconds=1)
        alternate = Workspace(id="z-previous-membership", name="测试历史工作区")
        db.add(alternate)
        db.flush()
        db.add_all([Membership(user_id=users["later"]["id"], workspace_id=alternate.id),
                    Entitlement(workspace_id=alternate.id, valid_until=now, disabled_at=now)])

    summary_path = "/admin/analytics/summary"
    for days in (7, 30):
        response = call(client, "GET", summary_path, admin, params={"range_days": days})
        assert response.status_code == 200, response.text
        summary = response.json()["data"]
        assert summary["as_of"] == now.isoformat()
        assert summary["active_users"] == summary["session_count"] == 0
        assert summary["account_status"] == {"active": 3, "due_soon": 2, "expired": 1, "disabled": 1}

    empty_counts = {"active": 0, "due_soon": 0, "expired": 0, "disabled": 0}
    scoped_counts = {"due": {"active": 1, "due_soon": 1}, "later": {"active": 1}, "disabled": {"disabled": 1}}
    for state, counts in scoped_counts.items():
        response = call(client, "GET", summary_path, admin, params={"user_id": users[state]["id"]})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["account_status"] == {**empty_counts, **counts}

    assert call(client, "GET", summary_path, merchant).status_code == 403
    merchant_report = call(client, "GET", "/reports/summary", merchant)
    assert merchant_report.status_code == 200 and "account_status" not in merchant_report.json()["data"]
    assert "account_status" not in call(client, "GET", "/admin/analytics/trends", admin).json()["data"]


def test_admin_due_soon_list_matches_overview_and_existing_renewal_flow(client, monkeypatch):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    users = {label: onboard(client, admin, f"renew_{label}")[2]
             for label in ("today", "boundary", "tie", "later", "expired", "disabled")}
    merchant = login(client, "renew_today", users["today"]["initial_password"])["access_token"]
    now = datetime.now(UTC)
    today = now.astimezone(accounts.SHANGHAI).date()
    boundary = accounts.expiry_cutoff(today + timedelta(days=14))

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return now.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    monkeypatch.setattr(accounts, "utc_now", lambda: now)
    cutoffs = {"today": accounts.expiry_cutoff(today), "boundary": boundary, "tie": boundary,
               "later": boundary + timedelta(microseconds=1), "expired": now, "disabled": boundary}
    with client.app.state.session_factory.begin() as db:
        for label, user in users.items():
            entitlement = db.get(Entitlement, user["workspace_id"])
            entitlement.valid_until = cutoffs[label]
            if label == "disabled":
                entitlement.disabled_at = now
        historical = Workspace(id="z-renewal-historical", name="曾用工作区")
        no_entitlement = Workspace(id="000-renewal-no-qualification", name="无资格工作区")
        db.add_all([historical, no_entitlement])
        db.flush()
        db.add_all([
            Membership(user_id=users["boundary"]["id"], workspace_id=historical.id),
            Membership(user_id=users["tie"]["id"], workspace_id=no_entitlement.id),
            Entitlement(workspace_id=historical.id, valid_until=accounts.expiry_cutoff(today)),
        ])

    def listing(**filters):
        response = call(client, "GET", "/admin/users", admin, params=filters)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def due(**filters):
        return listing(status="due_soon", **filters)

    first = due(limit=1)
    assert [row["id"] for row in first["items"]] == [users["today"]["id"]]
    normal_page = listing(limit=1)
    assert normal_page["next_cursor"]
    assert call(client, "GET", "/admin/users", admin, params={"cursor": first["next_cursor"]}).status_code == 422
    assert call(client, "GET", "/admin/users", admin,
                params={"status": "due_soon", "cursor": normal_page["next_cursor"]}).status_code == 422
    next_page = due(limit=1, cursor=first["next_cursor"])
    last_page = due(limit=1, cursor=next_page["next_cursor"])
    ids = [row["id"] for page in (first, next_page, last_page) for row in page["items"]]
    assert ids == [users["today"]["id"], *sorted([users["boundary"]["id"], users["tie"]["id"]])]
    assert last_page["next_cursor"] is None
    assert all(row["status"] == "active" for page in (first, next_page, last_page) for row in page["items"])
    filtered, = due(user_id=users["boundary"]["id"])["items"]
    assert filtered["workspace_id"] == users["boundary"]["workspace_id"]
    assert due(user_id=users["disabled"]["id"])["items"] == []
    assert [row["id"] for row in due(q="renew_tie")["items"]] == [users["tie"]["id"]]
    assert {row["id"] for row in due(expiry_from=(today + timedelta(days=14)).isoformat())["items"]} == set(ids[1:])
    assert listing(q="曾用工作区")["items"] == []
    assert len(listing()["items"]) == len(users)
    assert call(client, "GET", "/admin/users", merchant, params={"status": "due_soon"}).status_code == 403

    initial = call(client, "GET", "/admin/analytics/dashboard", admin, params={"overview": True}).json()["data"]
    assert initial["summary"]["account_status"]["due_soon"] == len(ids)
    path = f"/admin/users/{users['today']['id']}"
    renewal = call(client, "PATCH", path, admin, json={"valid_until": (today + timedelta(days=30)).isoformat()})
    assert renewal.status_code == 200, renewal.text
    assert [row["id"] for row in due()["items"]] == ids[1:]
    refreshed = call(client, "GET", "/admin/analytics/dashboard", admin, params={"overview": True}).json()["data"]
    assert refreshed["summary"]["account_status"]["due_soon"] == len(ids) - 1
