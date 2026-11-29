from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from app import runtime_reports
from app.runtime_models import LiveIncident, PlaybackTask
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import real_source_client


def test_dashboard_shares_cutoff_across_sections_and_session_pages(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room = open_room(client, admin, "snapshot-owner")
    other, _, other_android, other_room = open_room(client, admin, "snapshot-other")
    state = client.app.state
    cutoff = datetime(2026, 3, 10, 3, tzinfo=UTC)
    current = cutoff

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return current.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        outsider = authenticate_token(db, other_android, state.settings)
        device, old_device = add_devices(db, actor)
        outside_device, _ = add_devices(db, outsider)
        newest = add_scene(db, actor, room, device, cutoff - timedelta(hours=1))
        previous_day = datetime(2026, 3, 9, 15, 59, tzinfo=UTC)
        oldest = [add_scene(db, actor, room, device, previous_day) for _ in range(2)]
        earlier, last = sorted((scene.id for scene in oldest), reverse=True)
        add_scene(db, actor, room, device, cutoff - timedelta(hours=2), mode="shadow")
        add_scene(db, actor, room, device, cutoff + timedelta(seconds=2))
        add_scene(db, outsider, other_room, outside_device, cutoff - timedelta(hours=1))

        after_midnight = previous_day + timedelta(minutes=2)
        assigned = next(scene for scene in oldest if scene.id == earlier)
        completed = reply(db, assigned, after_midnight, device=old_device)
        receipt(db, completed, old_device, 100)
        receipt(db, completed, old_device, 900, status="completed", seq=2)
        receipt(db, completed, old_device, 1000, status="completed", seq=3)
        wrong_device = reply(db, assigned, after_midnight, device=old_device)
        receipt(db, wrong_device, device, 800, status="completed")
        awaiting = reply(db, assigned, cutoff - timedelta(seconds=2), device=device, status="playing")
        awaiting_id = awaiting.id
        db.add(LiveIncident(id=str(uuid4()), session_id=earlier, code="usb_unavailable", occurred_at=after_midnight))
        newest_id = newest.id

    def query(parameters=None, *, ops=False, token=None):
        prefix = "/admin/analytics" if ops else "/reports"
        return send(client, "GET", f"{prefix}/dashboard?{urlencode(parameters or {})}", token or (admin if ops else web))

    selected = {"room_id": room, "range_days": 7, "limit": 1}
    initial_response = query(selected)
    initial = data(initial_response)
    assert initial_response.headers["Cache-Control"] == "private, no-store"
    assert initial["as_of"] == initial["summary"]["as_of"] == initial["playback_latency"]["as_of"] == cutoff.isoformat()
    assert initial["window_start"] == initial["summary"]["window_start"] == initial["playback_latency"]["window_start"]
    assert initial["summary"]["session_count"] == 3 and initial["summary"]["reply_count"] == 1
    assert initial["summary"]["incident_count"] == 1 and initial["summary"]["incident_session_count"] == 1
    assert {row["day"]: row["reply_count"] for row in initial["trends"]["items"]}["2026-03-09"] == 1
    assert initial["exceptions"]["items"] == [{"code": "usb_unavailable", "count": 1}]
    assert initial["sessions"]["items"][0]["id"] == newest_id
    assert initial["sessions"]["items"][0]["reply_count"] == 0
    cursor = initial["sessions"]["next_cursor"]
    assert cursor

    admin_overview = data(query({"user_id": owner["id"], "overview": True, "limit": 1}, ops=True))
    assert set(admin_overview) == {"as_of", "window_start", "window_end", "summary", "sessions"}
    assert admin_overview["summary"]["session_count"] == 3 and admin_overview["summary"]["reply_count"] == 1
    assert admin_overview["summary"]["account_status"]["active"] == 1
    assert query({"room_id": other_room}).status_code == 404
    assert query(ops=True, token=web).status_code == 403
    assert query({"range_days": 10}).status_code == 422
    assert query({**selected, "range_days": 30, "cursor": cursor}).status_code == 422
    assert query({**selected, "cursor": cursor + "bad"}).status_code == 422
    assert query({"user_id": other["id"], "cursor": admin_overview["sessions"]["next_cursor"], "overview": True}, ops=True).status_code == 422

    with state.session_factory.begin() as db:
        task = db.get(PlaybackTask, awaiting_id)
        task.status = "completed"
        receipt(db, task, device, 3000, status="completed")
        db.add(LiveIncident(id=str(uuid4()), session_id=earlier, code="source_disconnected",
                            occurred_at=cutoff + timedelta(seconds=1)))
    current += timedelta(seconds=5)

    page = data(query({**selected, "cursor": cursor}))
    assert set(page) == {"as_of", "window_start", "window_end", "sessions"}
    assert page["as_of"] == initial["as_of"]
    row, = page["sessions"]["items"]
    assert (row["id"], row["reply_count"], row["incident_count"]) == (earlier, 1, 1)
    final_page = data(query({**selected, "cursor": page["sessions"]["next_cursor"]}))
    assert [row["id"] for row in final_page["sessions"]["items"]] == [last]
    assert final_page["sessions"]["next_cursor"] is None

    refreshed = data(query(selected))
    assert refreshed["as_of"] == current.isoformat()
    assert refreshed["summary"]["session_count"] == 4 and refreshed["summary"]["reply_count"] == 2
    assert refreshed["summary"]["incident_count"] == 2


def test_playback_totals_use_valid_completed_receipts_in_every_report(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room = open_room(client, admin, "completion-owner")
    state = client.app.state
    cutoff = datetime.now(UTC)

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return cutoff.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        current_device, original_device = add_devices(db, actor)
        scene = add_scene(db, actor, room, current_device, cutoff - timedelta(minutes=7))
        scene_id = scene.id
        created = cutoff - timedelta(minutes=5)
        for kind in ("reply", "narration"):
            source = "internal_narration" if kind == "narration" else scene.source
            without_ack = reply(db, scene, created, device=original_device, kind=kind, source=source)
            receipt(db, without_ack, original_device, 100)
            wrong_device = reply(db, scene, created, device=original_device, kind=kind, source=source)
            receipt(db, wrong_device, current_device, 1000, status="completed")
            early = reply(db, scene, created, device=original_device, kind=kind, source=source)
            early.dispatched_at = created + timedelta(seconds=2)
            receipt(db, early, original_device, 1000, status="completed")
            future = reply(db, scene, cutoff - timedelta(seconds=1), device=original_device, kind=kind, source=source)
            receipt(db, future, original_device, 1001, status="completed")
            if kind == "reply":
                future_reply_id = future.id
            delivered = reply(db, scene, created, device=original_device, status="stopped", kind=kind, source=source)
            receipt(db, delivered, original_device, 12_100, status="completed")
            receipt(db, delivered, original_device, 12_200, status="completed", seq=2)
        legacy = reply(db, scene, created)
        legacy.dispatched_at = None
        receipt(db, legacy, current_device, 500, status="completed")

    for prefix, token, filter_query in (("/reports", web, f"room_id={room}"),
                                         ("/admin/analytics", admin, f"user_id={owner['id']}")):
        def fetch(path):
            return data(send(client, "GET", f"{prefix}/{path}", token))

        summary = fetch(f"summary?{filter_query}")
        trends = fetch(f"trends?{filter_query}")
        listing = fetch(f"sessions?{filter_query}")
        dashboard = fetch(f"dashboard?{filter_query}")
        detail = fetch(f"sessions/{scene_id}")
        assert dashboard["summary"]["reply_count"] == dashboard["sessions"]["items"][0]["reply_count"] == 2
        assert summary["reply_count"] == listing["items"][0]["reply_count"] == detail["reply_count"] == 2
        assert sum(day["reply_count"] for day in trends["items"]) == 2
        assert detail["narration_count"] == 1
        pipeline = detail["pipeline"]
        assert pipeline["as_of"] == cutoff.isoformat()
        future_trace = next(trace for trace in pipeline["traces"] if trace["task_id"] == future_reply_id)
        assert future_trace["task_status"] == "completed" and future_trace["completed_at"] is None
        assert ("comment_decisions" in detail) == (prefix == "/reports")
