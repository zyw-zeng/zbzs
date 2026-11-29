from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import pytest

from app import runtime_reports, worker
from app.models import Membership
from app.runtime_models import CommentEvent, DeviceSignal, LiveIncident
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import PLATFORM_SESSION_ID, provision, real_source_client


def test_admin_scene_reports_link_the_recorded_account_with_the_correct_managed_workspace(real_source_client):
    client = real_source_client
    state = client.app.state
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    merchants = [open_room(client, admin, name) for name in ("same-name-a", "same-name-b")]
    expected_scenes = {}
    expected_observations = {}
    now = datetime.now(UTC)
    with state.session_factory.begin() as db:
        for owner, _web, android, room_id in merchants:
            actor = authenticate_token(db, android, state.settings)
            device, _ = add_devices(db, actor)
            for mode, expected in (("attended", expected_scenes), ("shadow", expected_observations)):
                scene = add_scene(db, actor, room_id, device, now - timedelta(minutes=5), mode=mode)
                scene.ended_at = now - timedelta(minutes=1)
                expected[scene.id] = owner
                if mode == "attended":
                    db.add(LiveIncident(id=str(uuid4()), session_id=scene.id, code="usb_unavailable", occurred_at=scene.ended_at))

    def get(path, token=admin):
        return data(send(client, "GET", path, token))

    def assert_identity(row, owner):
        assert row["workspace_name"] == "开播准备"
        assert row["merchant_user_id"] == owner["id"]
        assert row["merchant_username"] == owner["username"]

    prefix = "/admin/analytics"
    dashboard = get(prefix + "/dashboard?limit=1")
    second = get(f"{prefix}/dashboard?limit=1&{urlencode({'cursor': dashboard['sessions']['next_cursor']})}")
    pages = dashboard["sessions"]["items"] + second["sessions"]["items"]

    def usb_exceptions(prefix, dashboard, token=admin):
        params = urlencode({"code": "usb_unavailable", "snapshot": dashboard["exceptions"]["snapshot"]})
        return get(f"{prefix}/exception-events?{params}", token)["items"]

    exceptions = usb_exceptions(prefix, dashboard)
    assert {row["session_id"] for row in exceptions} == set(expected_scenes)
    for row in exceptions:
        assert_identity(row, expected_scenes[row["session_id"]])
    for rows, expected in (
        (pages, expected_scenes),
        (get(prefix + "/sessions")["items"], expected_scenes),
        (get(prefix + "/diagnostic-sessions")["items"], expected_observations),
    ):
        assert {row["id"] for row in rows} == set(expected)
        for row in rows:
            assert_identity(row, expected[row["id"]])
            assert_identity(get(f"{prefix}/sessions/{row['id']}"), expected[row["id"]])
            account = get(f"/admin/users/{row['merchant_user_id']}")
            assert account["workspace_id"] == expected[row["id"]]["workspace_id"]

    owner, web, _, _ = merchants[0]
    other = merchants[1][0]
    own_scene, = [scene for scene, account in expected_scenes.items() if account["id"] == owner["id"]]
    merchant_dashboard = get("/reports/dashboard", web)
    merchant_rows = [
        *merchant_dashboard["sessions"]["items"],
        *get("/reports/sessions", web)["items"],
        *get("/reports/diagnostic-sessions", web)["items"],
        get(f"/reports/sessions/{own_scene}", web),
        *usb_exceptions("/reports", merchant_dashboard, web),
    ]
    assert all("merchant_user_id" not in row and "merchant_username" not in row for row in merchant_rows)
    assert send(client, "GET", f"{prefix}/sessions/{own_scene}", web).status_code == 403

    with state.session_factory.begin() as db:
        db.delete(db.get(Membership, (owner["workspace_id"], owner["id"])))
        db.add(Membership(workspace_id=other["workspace_id"], user_id=owner["id"], role="member"))
    moved = get(f"{prefix}/sessions/{own_scene}")
    assert moved["merchant_username"] == owner["username"] and moved["merchant_user_id"] is None
    historical, = [row for row in usb_exceptions(prefix, dashboard) if row["session_id"] == own_scene]
    assert historical["merchant_username"] == owner["username"] and historical["merchant_user_id"] is None
    assert get(f"/admin/users/{owner['id']}")["workspace_id"] == other["workspace_id"]


def test_admin_reports_use_recorded_account_across_workspaces(real_source_client, monkeypatch):
    client = real_source_client
    state = client.app.state
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, _, old_login, old_room = open_room(client, admin, "report-owner")
    other, _, other_login, current_room = open_room(client, admin, "report-other")
    checked_at = datetime.now(UTC)

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return checked_at.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)

    def record(db, token, room_id, age, latency, *, signal=False):
        actor = authenticate_token(db, token, state.settings)
        device, _ = add_devices(db, actor)
        at = checked_at - timedelta(minutes=age)
        scene = add_scene(db, actor, room_id, device, at)
        scene.ended_at = at + timedelta(minutes=1)
        observation = add_scene(db, actor, room_id, device, at, mode="shadow")
        observation.ended_at = scene.ended_at
        task = reply(db, scene, at, device=device)
        receipt(db, task, device, latency)
        receipt(db, task, device, latency + 100, seq=2, status="completed")
        db.add(LiveIncident(id=str(uuid4()), session_id=scene.id, code="usb_unavailable", occurred_at=at))
        if signal:
            db.add(DeviceSignal(device_id=device, workspace_id=actor.workspace_id,
                                connection_id=str(uuid4()), seen_at=checked_at, usb_ready=True))
        return scene.id, observation.id

    with state.session_factory.begin() as db:
        before, before_observation = record(db, old_login, old_room, 20, 600, signal=True)
        db.delete(db.get(Membership, (owner["workspace_id"], owner["id"])))
        db.add(Membership(workspace_id=other["workspace_id"], user_id=owner["id"], role="member"))
    current_login = login(client, owner["username"], owner["initial_password"], "android")
    current_web = login(client, owner["username"], owner["initial_password"], "web")
    with state.session_factory.begin() as db:
        after, after_observation = record(db, current_login, current_room, 10, 900, signal=True)

    def get(endpoint, params=None, *, actor=admin, prefix="/admin/analytics"):
        return data(send(client, "GET", f"{prefix}/{endpoint}?{urlencode(params or {})}", actor))

    assert get("dashboard")["summary"]["active_users"] == get("summary")["active_users"] == 1
    with state.session_factory.begin() as db:
        other_scene, _ = record(db, other_login, current_room, 6, 2400)

    assert get("dashboard")["summary"]["active_users"] == get("summary")["active_users"] == 2
    selected = {"user_id": owner["id"], "source": "douyinlive"}
    dashboard = get("dashboard", {**selected, "limit": 1})
    previous_page = get("dashboard", {**selected, "limit": 1, "cursor": dashboard["sessions"]["next_cursor"]})
    assert previous_page["as_of"] == dashboard["as_of"]
    rows = dashboard["sessions"]["items"] + previous_page["sessions"]["items"]
    assert [row["id"] for row in rows] == [after, before]
    assert [row["merchant_user_id"] for row in rows] == [owner["id"], None]
    assert {row["merchant_username"] for row in rows} == {owner["username"]}
    for summary in (dashboard["summary"], get("summary", selected)):
        assert summary["active_users"] == summary["online_devices"] == 1
        assert summary["session_count"] == summary["reply_count"] == summary["incident_count"] == 2
        assert summary["account_status"]["active"] == 1
    assert {row["id"] for row in get("sessions", selected)["items"]} == {after, before}
    assert {row["id"] for row in get("diagnostic-sessions", selected)["items"]} == {after_observation, before_observation}
    assert sum(row["session_count"] for row in get("trends", selected)["items"]) == 2
    assert get("exceptions", selected)["items"] == [{"code": "usb_unavailable", "count": 2}]
    events = get("exception-events", {**selected, "code": "usb_unavailable", "snapshot": dashboard["exceptions"]["snapshot"]})
    assert {row["session_id"] for row in events["items"]} == {before, after}
    for latency in (dashboard["playback_latency"], get("playback-latency", selected)):
        group, = latency["items"]
        assert group["reply_tasks"] == group["sample_count"] == 2
        assert group["p95_ms"] == 900
    outcomes, = dashboard["comment_outcomes"]["items"]
    assert outcomes["received"] == outcomes["played"] == 2

    merchant = get("dashboard", actor=current_web, prefix="/reports")
    assert {row["id"] for row in merchant["sessions"]["items"]} == {after, other_scene}
    assert send(client, "GET", f"/reports/sessions/{before}", current_web).status_code == 404


def test_diagnostic_session_history_keeps_shadow_and_pre_start_failures_separate(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room_id = open_room(client, admin, "diagnostic-owner")
    _, other_web, other_android, other_room = open_room(client, admin, "diagnostic-other")
    state = client.app.state
    checked_at = datetime(2026, 3, 10, 3, tzinfo=UTC)
    current = checked_at

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return current.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)

    def comment(scene, when, source):
        return CommentEvent(id=str(uuid4()), session_id=scene, source=source, received_at=when,
                            decision="shadow", text="private-observed-comment")

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        other = authenticate_token(db, other_android, state.settings)
        device, _ = add_devices(db, actor)
        other_device, _ = add_devices(db, other)
        old = checked_at - timedelta(hours=1)
        real = add_scene(db, actor, room_id, device, old, mode="shadow")
        local = add_scene(db, actor, room_id, device, old, mode="shadow", source="fixture")
        local.status = "paused"
        failure = add_scene(db, actor, room_id, device, checked_at - timedelta(minutes=10))
        failure.started_at = None
        failure.status = "failed"
        failure.status_reason_code = "source_unavailable"
        ready = add_scene(db, actor, room_id, device, checked_at - timedelta(minutes=15), mode="shadow")
        ready.status, ready.started_at = "ready", None
        attended = add_scene(db, actor, room_id, device, checked_at - timedelta(minutes=20))
        add_scene(db, actor, room_id, device, checked_at - timedelta(minutes=21))
        older = add_scene(db, actor, room_id, device, checked_at - timedelta(days=10), mode="shadow")
        foreign = add_scene(db, other, other_room, other_device, old, mode="shadow")
        future = add_scene(db, actor, room_id, device, checked_at + timedelta(seconds=2), mode="shadow")
        received = old + timedelta(seconds=2)
        db.add_all([
            comment(real.id, received, "douyinlive"),
            comment(real.id, received + timedelta(seconds=1), "internal_narration"),
            comment(real.id, received + timedelta(seconds=2), "fixture"),
            comment(local.id, received, "fixture"),
            comment(foreign.id, received, "douyinlive"),
        ])
        real_id, local_id, failed_id, foreign_id, older_id, attended_id, future_id = (
            real.id, local.id, failure.id, foreign.id, older.id, attended.id, future.id,
        )

    def fetch(parameters=None, *, admin_view=False, token=None, endpoint="diagnostic-sessions"):
        prefix = "/admin/analytics" if admin_view else "/reports"
        return send(client, "GET", f"{prefix}/{endpoint}?{urlencode(parameters or {})}", token or (admin if admin_view else web))

    selection = {"room_id": room_id, "range_days": 7, "limit": 1}
    response = fetch(selection)
    first = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert set(first) == {"as_of", "window_start", "window_end", "items", "next_cursor"}
    assert first["as_of"] == checked_at.isoformat()
    failed, = first["items"]
    assert failed["id"] == failed_id and failed["mode"] == "attended" and failed["started_at"] is None
    assert failed["status_reason_code"] == "source_unavailable" and failed["comment_count"] == 0
    assert failed["last_comment_at"] is None
    cursor = first["next_cursor"]
    assert cursor and fetch({**selection, "range_days": 30, "cursor": cursor}).status_code == 422
    assert fetch({**selection, "cursor": cursor + "invalid"}).status_code == 422
    assert fetch({**selection, "cursor": cursor}, endpoint="dashboard").status_code == 422
    original_dashboard = data(fetch(selection, endpoint="dashboard"))
    assert original_dashboard["summary"]["session_count"] == 2
    assert original_dashboard["sessions"]["items"][0]["id"] == attended_id
    assert fetch({**selection, "cursor": original_dashboard["sessions"]["next_cursor"]}).status_code == 422

    with state.session_factory.begin() as db:
        db.add(comment(real_id, checked_at + timedelta(seconds=1), "douyinlive"))
    current += timedelta(seconds=5)

    page = data(fetch({**selection, "cursor": cursor}))
    last_page = data(fetch({**selection, "cursor": page["next_cursor"]}))
    rows = page["items"] + last_page["items"]
    assert [item["id"] for item in rows] == sorted([real_id, local_id], reverse=True)
    for item in rows:
        assert item["comment_count"] == 1 and item["last_comment_at"] == received.isoformat()
    assert page["as_of"] == last_page["as_of"] == first["as_of"] and last_page["next_cursor"] is None

    all_ours = data(fetch({"range_days": 30}))
    assert {item["id"] for item in all_ours["items"]} == {real_id, local_id, failed_id, older_id, future_id}
    actual = next(item for item in all_ours["items"] if item["id"] == real_id)
    assert actual["comment_count"] == 2
    assert actual["last_comment_at"] == (checked_at + timedelta(seconds=1)).isoformat()
    assert fetch({"room_id": other_room}).status_code == 404
    assert [item["id"] for item in data(fetch(token=other_web))["items"]] == [foreign_id]
    assert fetch(admin_view=True, token=web).status_code == 403
    admin_response = fetch({"user_id": owner["id"]}, admin_view=True)
    assert {item["id"] for item in data(admin_response)["items"]} >= {real_id, local_id, failed_id}
    assert foreign_id not in admin_response.text and "private-observed-comment" not in admin_response.text
    detail = send(client, "GET", f"/admin/analytics/sessions/{real_id}", admin)
    assert "private-observed-comment" not in detail.text and data(detail)["created_at"] == old.isoformat()
    owner_detail = data(send(client, "GET", f"/reports/sessions/{real_id}", web))
    assert any(item["text"] == "private-observed-comment" for item in owner_detail["comment_decisions"])


@pytest.mark.parametrize("ending", ("stop", "revoke"))
def test_stopping_a_ready_scene_does_not_claim_the_room(real_source_client, ending):
    client = real_source_client
    android, _, running_id = provision(client, mode="shadow")
    running_path = f"/app/sessions/{running_id}"
    prepared = data(send(client, "GET", running_path, android))
    owner = admin = None
    draft_actor, draft_room = android, prepared["room_id"]
    if ending == "revoke":
        admin = login(client, "platform-admin", "local-worker-admin-only", "web")
        owner, _, draft_actor, draft_room = open_room(client, admin, "other-ready-merchant")
    second = data(send(client, "POST", "/app/installations", draft_actor, {
        "installation_id": str(uuid4()), "label": "另一安装",
    }), 201)
    draft = data(send(client, "POST", "/app/sessions", draft_actor, {
        "room_id": draft_room, "device_id": second["id"], "mode": "shadow",
    }), 201)
    running = data(send(client, "POST", running_path + "/controls", android, {
        "action": "start", "expected_generation": prepared["generation"],
    }), 202)
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)

    draft_path = f"/app/sessions/{draft['id']}"
    if ending == "stop":
        stop = {"action": "stop", "expected_generation": draft["generation"]}
        ended = data(send(client, "POST", draft_path + "/controls", draft_actor, stop, key="stop-unused-scene"), 202)
        assert ended["status_reason_code"] == "user_stopped"
        assert data(send(client, "POST", draft_path + "/controls", draft_actor, stop, key="stop-unused-scene"), 202) == ended
    else:
        grants = f"/admin/users/{owner['id']}/room-grants"
        grant, = data(send(client, "GET", grants, admin))["items"]
        data(send(client, "POST", f"{grants}/{grant['id']}/revoke", admin, {"authorization_ref": "REVOKE-READY"}, etag=grant["etag"]))
        ended = data(send(client, "GET", draft_path, draft_actor))
        assert ended["status_reason_code"] == "authorization_revoked"
    assert ended["status"] == "ended" and ended["started_at"] is None
    assert ended["generation"] == draft["generation"] + 1
    current = data(send(client, "GET", running_path, android))
    assert current["status"] == "active" and current["generation"] == running["generation"]
    assert current["platform_session_id"] == PLATFORM_SESSION_ID
