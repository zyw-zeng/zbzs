from datetime import timedelta
from uuid import uuid4

from app import operations
from app.models import Room
from app.runtime_models import LiveIncident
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


def test_operations_counts_live_reply_backlog_across_all_scenes(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, _, android, _ = open_room(client, admin, "ops-queue")
    state = client.app.state
    monkeypatch.setattr(operations, "utc_now", lambda: NOW)

    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)

        def scene(label, age, status="active", **scope):
            room = Room(id=str(uuid4()), workspace_id=actor.workspace_id, room_key=label, label=label)
            db.add(room)
            device, _ = add_devices(db, actor)
            row = add_scene(db, actor, room.id, device, NOW - seconds(age), **scope)
            row.status = status
            row.ended_at = None
            return row

        def waiting(row, age, status="queued", *, kind="reply", old_generation=False):
            task = reply(db, row, NOW - seconds(age), status=status, kind=kind)
            task.generation = row.generation - int(old_generation)

        depth = scene("ops-depth", 30)
        for status in ("queued", "generating", "ready", "queued"):
            waiting(depth, 1, status)
        age = scene("ops-age", 60)
        waiting(age, 3)
        waiting(age, 5, old_generation=True)
        waiting(age, 12)
        waiting(age, -1)
        waiting(age, 5, kind="narration")
        waiting(age, 5, "dispatched")
        near = scene("ops-below-limit", 90)
        for _ in range(3):
            waiting(near, 2.999)
        for row in (scene("ops-fixture", 100, source="fixture"), scene("ops-shadow", 110, mode="shadow"),
                    scene("ops-paused", 120, status="paused")):
            waiting(row, 5)
        depth_id, age_id, near_id = depth.id, age.id, near.id

    limited = data(send(client, "GET", PATH + "?limit=1", admin))
    assert limited["alert_limits"] == {"queue_wait_seconds": 3, "queue_waiting_replies": 4,
                                       "reply_latency_ms": 6000, "lease_incidents": 3, "window_minutes": 15}
    assert alert_counts(limited)["reply_queue_backlog"] == 2
    assert [row["id"] for row in limited["sessions"]] == [depth_id]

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
    assert "private-" not in response.text


def test_operations_alerts_count_first_device_start_and_recent_lease_incidents(real_source_client, monkeypatch):
    client = real_source_client
    admin = admin_token(client)
    _, _, android, room_id = open_room(client, admin, "ops-receipts")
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
        shadow = add_scene(db, actor, room_id, current, since - seconds(60), mode="shadow")
        demo = add_scene(db, actor, room_id, current, since - seconds(60), source="fixture")

        actual = reply(db, active, NOW - seconds(8), device=original)
        receipt(db, actual, original, 6001)
        receipt(db, actual, original, 7100, seq=2)
        receipt(db, actual, current, 20)
        receipt(db, actual, original, -1, seq=3)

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
        active_id = active.id

    response = send(client, "GET", PATH + "?limit=1", admin)
    snapshot = data(response)
    counts = alert_counts(snapshot)
    assert counts["reply_latency_over_budget"] == 2
    assert counts["lease_flapping"] == 1
    row, = snapshot["sessions"]
    assert row["id"] == active_id
    assert set(row["alert_codes"]) == {"reply_latency_over_budget", "lease_flapping"}
    assert "private-" not in response.text
