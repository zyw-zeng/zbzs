from datetime import datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from app import runtime_reports
from app.runtime_models import DeviceSignal, LiveIncident
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import NOW, add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import real_source_client


def test_report_source_filters_scene_metrics_and_binds_snapshot_pagination(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room_id = open_room(client, admin, "report-source-owner")
    _, other_web, other_android, other_room = open_room(client, admin, "report-source-other")

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return NOW.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    state = client.app.state
    start = NOW - timedelta(hours=2)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        outsider = authenticate_token(db, other_android, state.settings)
        device, _ = add_devices(db, actor)
        other_device, _ = add_devices(db, outsider)
        real = add_scene(db, actor, room_id, device, start)
        older_real = add_scene(db, actor, room_id, device, start - timedelta(days=1))
        demo = add_scene(db, actor, room_id, device, start + timedelta(minutes=1), source="fixture")
        observed = add_scene(db, actor, room_id, device, start, mode="shadow")
        demo_observed = add_scene(db, actor, room_id, device, start, mode="shadow", source="fixture")
        foreign = add_scene(db, outsider, other_room, other_device, start)
        real.status = "active"
        real.lease_expires_at = NOW + timedelta(seconds=4)
        db.add(DeviceSignal(device_id=device, workspace_id=actor.workspace_id, connection_id="test-connection",
                            usb_ready=True, route="mock-USB", seen_at=NOW))
        for scene in (real, older_real, demo, foreign):
            task = reply(db, scene, start + timedelta(minutes=2))
            receipt(db, task, scene.device_id, 20)
            receipt(db, task, scene.device_id, 200, status="completed", seq=2)
            db.add(LiveIncident(id=str(uuid4()), session_id=scene.id, code="usb_unavailable", occurred_at=start))
        real_id, older_id, demo_id, observed_id, demo_observed_id = (
            real.id, older_real.id, demo.id, observed.id, demo_observed.id,
        )

    def call(endpoint, source=None, *, as_admin=False, token=None, **params):
        prefix = "/admin/analytics" if as_admin else "/reports"
        if source is not None:
            params["source"] = source
        params.update({"user_id": owner["id"]} if as_admin else {"room_id": room_id})
        return send(client, "GET", f"{prefix}/{endpoint}?{urlencode(params)}", token or (admin if as_admin else web))

    mixed = data(call("dashboard"))
    assert mixed["summary"]["session_count"] == mixed["summary"]["reply_count"] == 3
    assert mixed["sessions"]["items"][0]["id"] == demo_id
    live = data(call("dashboard", "douyinlive", limit=1))
    local = data(call("dashboard", "fixture"))
    assert (live["summary"]["session_count"], live["summary"]["reply_count"], live["summary"]["active_sessions"]) == (2, 2, 1)
    assert (local["summary"]["session_count"], local["summary"]["reply_count"], local["summary"]["active_sessions"]) == (1, 1, 0)
    assert live["summary"]["online_devices"] == local["summary"]["online_devices"] == 1
    assert sum(row["reply_count"] for row in live["trends"]["items"]) == 2
    assert live["exceptions"]["items"] == [{"code": "usb_unavailable", "count": 2}]
    assert [row["source"] for row in live["playback_latency"]["items"]] == ["douyinlive"]
    assert [row["sample_count"] for row in live["playback_latency"]["items"]] == [2]
    assert [row["id"] for row in local["sessions"]["items"]] == [demo_id]

    cursor = live["sessions"]["next_cursor"]
    assert live["sessions"]["items"][0]["id"] == real_id and cursor
    assert data(call("dashboard", "douyinlive", cursor=cursor))["sessions"]["items"][0]["id"] == older_id
    assert call("dashboard", cursor=cursor).status_code == 422
    assert call("dashboard", "fixture", cursor=cursor).status_code == 422
    exception = {"code": "usb_unavailable", "snapshot": live["exceptions"]["snapshot"]}
    assert {row["session_id"] for row in data(call("exception-events", "douyinlive", **exception))["items"]} == {real_id, older_id}
    assert call("exception-events", "fixture", **exception).status_code == 422
    history = data(call("diagnostic-sessions", limit=1))
    assert history["next_cursor"] and call("diagnostic-sessions", "fixture", cursor=history["next_cursor"]).status_code == 422
    assert [row["id"] for row in data(call("diagnostic-sessions", "douyinlive"))["items"]] == [observed_id]
    assert [row["id"] for row in data(call("diagnostic-sessions", "fixture"))["items"]] == [demo_observed_id]

    overview = data(call("dashboard", "fixture", as_admin=True, overview="true"))
    assert overview["summary"]["session_count"] == overview["summary"]["account_status"]["active"] == 1
    assert data(call("dashboard", "douyinlive", as_admin=True))["summary"]["reply_count"] == 2
    assert data(call("summary", "fixture"))["reply_count"] == 1
    assert [row["source"] for row in data(call("playback-latency", "fixture"))["items"]] == ["fixture"]
    assert call("dashboard", "other").status_code == 422
    assert call("dashboard", "fixture", token=other_web).status_code == 404
