from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from app import runtime_reports
from app.models import Room
from app.runtime_contracts import DEVICE_TRANSFER_EVENT
from app.runtime_models import LiveIncident
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, reply
from test_runtime import data, login, send
from test_worker import real_source_client


def test_exception_drilldown_keeps_dashboard_scope_and_snapshot(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room_id = open_room(client, admin, "event-owner")
    other_owner, other_web, other_android, other_room = open_room(client, admin, "event-other")
    state = client.app.state
    cutoff = datetime(2026, 3, 10, 3, tzinfo=UTC)
    current = cutoff

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return current.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)

    def event(db, scene_id, when, code="usb_unavailable"):
        record_id = str(uuid4())
        db.add(LiveIncident(id=record_id, session_id=scene_id, code=code, occurred_at=when))
        return record_id

    when = cutoff - timedelta(minutes=10)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        outsider = authenticate_token(db, other_android, state.settings)
        device_id, _ = add_devices(db, actor)
        other_device_id, _ = add_devices(db, outsider)
        alternate = Room(workspace_id=actor.workspace_id, room_key="another-room", label="另一直播间")
        db.add(alternate)
        db.flush()
        alternate_id = alternate.id
        scene = add_scene(db, actor, room_id, device_id, cutoff - timedelta(hours=1))
        scene_id = scene.id
        fixture = add_scene(db, actor, room_id, device_id, cutoff - timedelta(hours=1), source="fixture")
        fixture_id = fixture.id
        shadow = add_scene(db, actor, room_id, device_id, cutoff - timedelta(hours=1), mode="shadow")
        unstarted = add_scene(db, actor, room_id, device_id, cutoff - timedelta(hours=1))
        unstarted.started_at = None
        old = add_scene(db, actor, room_id, device_id, cutoff - timedelta(days=10))
        alternate_scene = add_scene(db, actor, alternate_id, device_id, cutoff - timedelta(hours=1))
        foreign = add_scene(db, outsider, other_room, other_device_id, cutoff - timedelta(hours=1))
        owned = [event(db, scene_id, when), event(db, scene_id, when)]
        fixture_event = event(db, fixture_id, when - timedelta(seconds=1))
        disconnect = event(db, scene_id, when, "source_disconnected")
        event(db, scene_id, when, DEVICE_TRANSFER_EVENT)
        for irrelevant in (shadow, unstarted, foreign):
            event(db, irrelevant.id, when)
        alternate_event = event(db, alternate_scene.id, when)
        older_event = event(db, old.id, cutoff - timedelta(days=9))
        reply(db, scene, when)

    def fetch(endpoint, params, *, ops=False, token=None):
        prefix = "/admin/analytics" if ops else "/reports"
        return send(client, "GET", f"{prefix}/{endpoint}?{urlencode(params)}", token or (admin if ops else web))

    selected = {"range_days": 7, "room_id": room_id}
    dashboard = data(fetch("dashboard", selected))
    assert dashboard["exceptions"]["items"] == [
        {"code": "source_disconnected", "count": 1}, {"code": "usb_unavailable", "count": 3},
    ]
    snapshot = dashboard["exceptions"]["snapshot"]
    query = {**selected, "code": "usb_unavailable", "snapshot": snapshot, "limit": 1}
    assert fetch("exception-events", {**selected, "code": "usb_unavailable"}).status_code == 422
    response = fetch("exception-events", query)
    first = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert first["code"] == query["code"] and first["items"][0]["session_id"] == scene_id
    assert "private-source-body" not in response.text and "private-approved-copy" not in response.text
    assert all(first[key] == dashboard[key] for key in ("as_of", "window_start", "window_end"))
    cursor = first["next_cursor"]
    assert cursor
    assert fetch("exception-events", {**query, "snapshot": snapshot + "changed"}).status_code == 422
    assert fetch("exception-events", {**query, "cursor": cursor + "changed"}).status_code == 422
    assert fetch("exception-events", {**query, "room_id": alternate_id}).status_code == 422
    assert fetch("exception-events", {**query, "range_days": 30}).status_code == 422
    assert fetch("exception-events", {**query, "room_id": other_room}).status_code == 404
    assert fetch("exception-events", {**query, "room_id": other_room}, token=other_web).status_code == 422
    assert fetch("exception-events", {**query, "cursor": cursor, "code": "source_disconnected"}).status_code == 422

    with state.session_factory.begin() as db:
        late = event(db, scene_id, cutoff + timedelta(seconds=1))
    current += timedelta(seconds=5)

    second = data(fetch("exception-events", {**query, "cursor": cursor}))
    third = data(fetch("exception-events", {**query, "cursor": second["next_cursor"]}))
    rows = first["items"] + second["items"] + third["items"]
    assert [row["id"] for row in rows] == sorted(owned, reverse=True) + [fixture_event]
    assert [row["source"] for row in rows] == ["douyinlive", "douyinlive", "fixture"]
    assert all(set(row) == {"id", "session_id", "code", "occurred_at", "room_label", "workspace_name", "source"} for row in rows)
    assert third["next_cursor"] is None and second["as_of"] == third["as_of"] == first["as_of"]
    assert data(fetch("exception-events", {**query, "code": "source_disconnected"}))["items"][0]["id"] == disconnect
    assert data(fetch("exception-events", {**query, "code": DEVICE_TRANSFER_EVENT}))["items"] == []
    refreshed = data(fetch("dashboard", selected))
    new_query = {**query, "snapshot": refreshed["exceptions"]["snapshot"]}
    assert data(fetch("exception-events", new_query))["items"][0]["id"] == late
    assert fetch("exception-events", {**new_query, "cursor": cursor}).status_code == 422
    month = {**query, "range_days": 30, "limit": 20}
    month["snapshot"] = data(fetch("dashboard", {**selected, "range_days": 30}))["exceptions"]["snapshot"]
    assert {row["id"] for row in data(fetch("exception-events", month))["items"]} == {
        *owned, fixture_event, late, older_event,
    }

    admin_selected = {"range_days": 7, "user_id": owner["id"]}
    admin_dashboard = data(fetch("dashboard", admin_selected, ops=True))
    admin_query = {**admin_selected, "code": "usb_unavailable", "snapshot": admin_dashboard["exceptions"]["snapshot"]}
    admin_response = fetch("exception-events", admin_query, ops=True)
    assert {row["id"] for row in data(admin_response)["items"]} == {*owned, fixture_event, alternate_event, late}
    assert {row["workspace_name"] for row in data(admin_response)["items"]} == {"开播准备"}
    assert "private-source-body" not in admin_response.text
    assert fetch("exception-events", admin_query, ops=True, token=web).status_code == 403
    assert fetch("exception-events", {**admin_query, "user_id": other_owner["id"]}, ops=True).status_code == 422
    assert fetch("exception-events", {**admin_query, "snapshot": snapshot}, ops=True).status_code == 422
