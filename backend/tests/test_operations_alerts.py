from datetime import timedelta
from uuid import uuid4

import pytest

from app import operations
from app.models import Room
from app.runtime_models import DeviceSignal, LiveIncident
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_operations import PATH, admin_token
from test_playback_latency import NOW, add_devices, add_scene, receipt, reply
from test_runtime import data, send
from test_worker import real_source_client


def seconds(value):
    return timedelta(seconds=value)


def alert_counts(snapshot):
    return {alert["code"]: alert["count"] for alert in snapshot["alerts"]}


def find_alert(snapshot, code):
    return next(alert for alert in snapshot["alerts"] if alert["code"] == code)


@pytest.mark.parametrize(("group", "latest_code", "other_code"), [
    ("source_faults", "platform_session_changed", "source_disconnected"),
    ("tts_faults", "tts_timeout", "tts_invalid_audio"),
    ("device_faults", "device_playback_failed", "usb_unavailable"),
])
def test_fault_alerts_keep_occurrence_counts_and_link_recent_ended_and_paused_scenes(
    real_source_client, monkeypatch, group, latest_code, other_code,
):
    client = real_source_client
    admin = admin_token(client)
    _, web, android, room_id = open_room(client, admin, "source-alert-owner")
    _, other_web, other_android, other_room = open_room(client, admin, "source-alert-other")
    state = client.app.state
    monkeypatch.setattr(operations, "utc_now", lambda: NOW)
    empty = data(send(client, "GET", PATH, admin))
    assert empty["summary"][group] == 0 and group not in alert_counts(empty)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        other_actor = authenticate_token(db, other_android, state.settings)
        device, _ = add_devices(db, actor)
        other_device, _ = add_devices(db, other_actor)
        specs = [
            (actor, room_id, device, "ended", 0),
            (actor, room_id, device, "paused", 2),
            (other_actor, other_room, other_device, "ended", 2),
            (actor, room_id, device, "ended", 4),
            (actor, room_id, device, "ended", 5),
            (actor, room_id, device, "ended", 6),
            (actor, room_id, device, "ended", 7),
        ]
        expected = []
        for i, (owner, room, device_id, status, age) in enumerate(specs):
            row = add_scene(db, owner, room, device_id, NOW - seconds(120 + i),
                            source="fixture" if i == 2 else "douyinlive", mode="shadow" if i == 1 else "attended")
            row.status = status
            row.room_label = f"故障场次 {i + 1}"
            if status == "paused":
                row.ended_at = None
            observed = NOW - seconds(age)
            code = latest_code if i == 0 else other_code
            db.add(LiveIncident(id=f"latest-{i:02d}", session_id=row.id, code=code, occurred_at=observed))
            count = 2 if i == 0 else 1
            expected.append((row.id, row.room_label, status, count, observed, code))
            if i == 0:
                ended_id = row.id
                db.add(LiveIncident(id="earlier-tie", session_id=row.id, code=other_code, occurred_at=NOW))
                for fault, at in (
                    (other_code, NOW - seconds(900)),
                    (other_code, NOW + seconds(1)),
                    ("https://private.example/private-provider-error", NOW),
                ):
                    db.add(LiveIncident(id=str(uuid4()), session_id=row.id, code=fault, occurred_at=at))
            if i == 1:
                cross_group_code = "tts_timeout" if group == "source_faults" else "source_disconnected"
                db.add(LiveIncident(id=str(uuid4()), session_id=row.id, code=cross_group_code, occurred_at=NOW))
        visible = add_scene(db, other_actor, other_room, other_device, NOW - seconds(60))
        visible.status = "active"
        visible.ended_at = None
        visible_id = visible.id

    assert send(client, "GET", PATH, web).status_code == 403
    assert send(client, "GET", f"/reports/sessions/{ended_id}", other_web).status_code == 404
    response = send(client, "GET", PATH + "?limit=1", admin)
    snapshot = data(response)
    fault = find_alert(snapshot, group)
    assert snapshot["summary"][group] == fault["count"] == 8
    assert fault["scene_count"] == 7
    assert [row["id"] for row in snapshot["sessions"]] == [visible_id]
    expected.sort(key=lambda item: (NOW - item[4], item[0]))
    assert fault["scenes"] == [
        {"id": scene_id, "workspace_name": "开播准备", "room_label": name, "status": status,
         "count": count, "observed_at": observed.isoformat(), "last_fault_code": code}
        for scene_id, name, status, count, observed, code in expected[:5]
    ]
    assert "private-provider-error" not in response.text and "platform_session_id" not in response.text
    detail = data(send(client, "GET", f"/admin/analytics/sessions/{ended_id}", admin))
    assert detail["status"] == "ended"


def test_operations_counts_live_reply_backlog_across_all_scenes(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, _, android, room_id = open_room(client, admin, "ops-queue")
    state = client.app.state
    monkeypatch.setattr(operations, "utc_now", lambda: NOW)

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)

        def scene(label, age, status="active", *, existing_room=None, **scope):
            room = db.get(Room, existing_room) if existing_room else Room(
                id=str(uuid4()), workspace_id=actor.workspace_id, room_key=label, label=label,
            )
            if existing_room is None:
                db.add(room)
            device, _ = add_devices(db, actor)
            row = add_scene(db, actor, room.id, device, NOW - seconds(age), **scope)
            row.platform_room_key = room.room_key
            row.status = status
            row.ended_at = None
            return row

        def waiting(row, age, status="queued", *, kind="reply", old_generation=False):
            task = reply(db, row, NOW - seconds(age), status=status, kind=kind)
            task.generation = row.generation - int(old_generation)

        depth = scene("ops-depth", 30, existing_room=room_id)
        depth.lease_id = "private-valid-lease"
        depth.lease_expires_at = NOW + seconds(1)
        depth.source_owner = "private-test-source-owner"
        depth.source_expires_at = NOW + seconds(2)
        db.add(DeviceSignal(device_id=depth.device_id, workspace_id=actor.workspace_id, connection_id=str(uuid4()),
                            seen_at=NOW, usb_ready=True))
        for status in ("queued", "generating", "ready", "queued"):
            waiting(depth, 1, status)
        age = scene("ops-age", 60)
        age.lease_id = "private-expired-lease"
        age.lease_expires_at = NOW
        waiting(age, 3)
        waiting(age, 5, old_generation=True)
        waiting(age, 12)
        waiting(age, -1)
        waiting(age, 5, kind="narration")
        waiting(age, 5, "dispatched")
        near = scene("ops-below-limit", 90)
        near.lease_expires_at = NOW + seconds(1)
        for _ in range(3):
            waiting(near, 2.999)
        for row in (scene("ops-fixture", 100, source="fixture"), scene("ops-shadow", 110, mode="shadow"),
                    scene("ops-paused", 120, status="paused")):
            waiting(row, 5)
        depth_id, age_id, near_id, holder_code = depth.id, age.id, near.id, depth.device_id[-8:]

    limited = data(send(client, "GET", PATH + "?limit=1", admin))
    assert limited["alert_limits"] == {"queue_wait_seconds": 3, "queue_waiting_replies": 4,
                                       "reply_latency_ms": 6000, "lease_incidents": 3, "window_minutes": 15}
    assert alert_counts(limited)["reply_queue_backlog"] == 2
    assert [row["id"] for row in limited["sessions"]] == [depth_id]
    backlog = find_alert(limited, "reply_queue_backlog")
    assert backlog["scene_count"] == 2
    assert backlog["scenes"] == [
        {"id": age_id, "workspace_name": "开播准备", "room_label": "统计范围", "status": "active",
         "count": 1, "observed_at": (NOW - seconds(3)).isoformat()},
        {"id": depth_id, "workspace_name": "开播准备", "room_label": "统计范围", "status": "active",
         "count": 4, "observed_at": (NOW - seconds(1)).isoformat()},
    ]

    response = send(client, "GET", PATH, admin)
    snapshot = data(response)
    for row in snapshot["sessions"]:
        if row["id"] in (depth_id, age_id):
            assert row["alert_codes"] == ["reply_queue_backlog"]
            expected_queue = (4, 1) if row["id"] == depth_id else (1, 3)
        else:
            assert row["alert_codes"] == []
            expected_queue = (3, 2) if row["id"] == near_id else (0, None)
        assert (row["reply_queue_waiting"], row["oldest_reply_wait_seconds"]) == expected_queue
        assert row["lease_holder_code"] == (holder_code if row["id"] == depth_id else None)
        assert row["playback_available"] is (row["id"] == depth_id)
        assert row["current_task_kind"] is None and row["current_task_status"] is None
    assert "private-" not in response.text


def test_operations_alerts_count_first_device_start_and_recent_lease_incidents(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, web, android, room_id = open_room(client, admin, "ops-receipts")
    state = client.app.state
    monkeypatch.setattr(operations, "utc_now", lambda: NOW)
    since = NOW - timedelta(minutes=15)

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        current, original = add_devices(db, actor)
        old = add_scene(db, actor, room_id, current, since - seconds(60))
        active = add_scene(db, actor, room_id, current, NOW - seconds(60))
        active.status = "paused"
        active.ended_at = None
        active.lease_id = "private-inactive-lease"
        active.lease_expires_at = NOW + seconds(1)
        shadow = add_scene(db, actor, room_id, current, since - seconds(60), mode="shadow")
        demo = add_scene(db, actor, room_id, current, since - seconds(60), source="fixture")

        actual = reply(db, active, NOW - seconds(8), device=original)
        receipt(db, actual, original, 6001)
        receipt(db, actual, original, 7100, seq=2)
        receipt(db, actual, current, 20)
        receipt(db, actual, original, -1, seq=3)

        recent = reply(db, active, NOW - seconds(7))
        receipt(db, recent, current, 6100)

        first_in_window = reply(db, old, since - seconds(6))
        receipt(db, first_in_window, current, 6001)
        at_start = reply(db, old, since - seconds(7))
        receipt(db, at_start, current, 7000)
        receipt(db, at_start, current, 8000, seq=2)
        for row, when, delay in (
            (active, NOW - seconds(8), 6000), (active, NOW - seconds(6), 6001),
            (active, NOW - seconds(12), 12000), (active, NOW - seconds(12.001), 12001),
            (shadow, NOW - seconds(8), 8000), (demo, NOW - seconds(8), 8000),
        ):
            receipt(db, reply(db, row, when), current, delay)

        def record(row, *entries):
            db.add_all(LiveIncident(id=str(uuid4()), session_id=row.id, code=code, occurred_at=when)
                       for code, when in entries)

        repeated = (
            ("source_lease_expired", NOW - seconds(60)), ("lease_expired", NOW - seconds(30)),
            ("device_heartbeat_timeout", NOW - seconds(1)),
        )
        record(active, *repeated)
        record(old, *repeated[:2], ("device_heartbeat_timeout", since),
               ("device_heartbeat_timeout", NOW + seconds(1)), ("device_reconnected", NOW))
        record(demo, *repeated)
        record(shadow, *repeated)
        active_id, ended_id = active.id, old.id

    response = send(client, "GET", PATH + "?limit=1", admin)
    snapshot = data(response)
    counts = alert_counts(snapshot)
    assert counts["reply_latency_over_budget"] == 3
    assert counts["lease_flapping"] == 1
    latency = find_alert(snapshot, "reply_latency_over_budget")
    assert latency["scene_count"] == 2
    assert [(scene["id"], scene["status"], scene["count"], scene["observed_at"]) for scene in latency["scenes"]] == [
        (active_id, "paused", 2, (NOW - seconds(0.9)).isoformat()),
        (ended_id, "ended", 1, (since + timedelta(milliseconds=1)).isoformat()),
    ]
    lease = find_alert(snapshot, "lease_flapping")
    assert lease["scene_count"] == 1
    assert [(scene["id"], scene["count"], scene["observed_at"]) for scene in lease["scenes"]] == [
        (active_id, 3, (NOW - seconds(1)).isoformat()),
    ]
    row, = snapshot["sessions"]
    assert row["id"] == active_id
    assert row["lease_holder_code"] is None
    assert set(row["alert_codes"]) == {"reply_latency_over_budget", "lease_flapping"}
    assert "private-" not in response.text

    detail_path = f"/admin/analytics/sessions/{ended_id}"
    detail = send(client, "GET", detail_path, admin)
    assert data(detail)["id"] == ended_id and data(detail)["status"] == "ended"
    assert "comment_decisions" not in data(detail) and "private-" not in detail.text
    assert send(client, "GET", detail_path, web).status_code == 403


def test_operations_alert_scene_preview_caps_list_without_changing_counts(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, _, android, room_id = open_room(client, admin, "ops-preview")
    state = client.app.state
    monkeypatch.setattr(operations, "utc_now", lambda: NOW)
    matching_ids = []

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        device, _ = add_devices(db, actor)
        for _ in range(6):
            row = add_scene(db, actor, room_id, device, NOW - seconds(120))
            matching_ids.append(row.id)
            for age in (60, 30, 1):
                db.add(LiveIncident(id=str(uuid4()), session_id=row.id, code="lease_expired", occurred_at=NOW - seconds(age)))

    snapshot = data(send(client, "GET", PATH + "?limit=1", admin))
    lease = find_alert(snapshot, "lease_flapping")
    assert snapshot["sessions"] == []
    assert lease["count"] == lease["scene_count"] == 6
    assert [scene["id"] for scene in lease["scenes"]] == sorted(matching_ids)[:5]
    assert all(scene["count"] == 3 and scene["status"] == "ended" for scene in lease["scenes"])
