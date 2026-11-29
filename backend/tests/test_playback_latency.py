from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app import pipeline, runtime_reports
from app.models import Installation, Room
from app.runtime_models import CommentEvent, LiveSession, PlaybackReceipt, PlaybackTask
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_runtime import data, login, send
from test_worker import real_source_client


NOW = datetime(2026, 3, 10, 3, tzinfo=UTC)
WINDOW = datetime(2026, 3, 3, 16, tzinfo=UTC)


def add_devices(db, actor):
    devices = [Installation(workspace_id=actor.workspace_id, user_id=actor.user_id,
                            installation_id=str(uuid4()), label=label) for label in ("现在设备", "旧设备")]
    db.add_all(devices)
    db.flush()
    return tuple(device.id for device in devices)


def add_scene(db, actor, room_id, device_id, started_at, *, source="douyinlive", mode="attended"):
    scene = LiveSession(
        id=str(uuid4()), workspace_id=actor.workspace_id, room_id=room_id, room_label="统计范围",
        platform_room_key=room_id, platform_session_id=str(uuid4()), source=source,
        user_id=actor.user_id, controller_session_id=actor.session_id, device_id=device_id,
        mode=mode, status="ended", generation=5, started_at=started_at,
        created_at=started_at, ended_at=NOW,
    )
    db.add(scene)
    db.flush()
    return scene


def reply(db, scene, when, *, device=None, status="completed", kind="reply", source=None):
    comment = CommentEvent(id=str(uuid4()), session_id=scene.id, source=source or scene.source,
                           text="private-source-body", received_at=when, decision="queued")
    db.add(comment)
    db.flush()
    task = PlaybackTask(id=str(uuid4()), session_id=scene.id, comment_id=comment.id, delivery_device_id=device,
                        kind=kind, status=status, generation=1, created_at=when, dispatched_at=when,
                        expires_at=when + timedelta(seconds=12), answer="private-approved-copy",
                        audio_sha256="", audio_size=0, duration_ms=0, faq_revision=1, config_revision=1)
    db.add(task)
    db.flush()
    return task


def receipt(db, task, device_id, delay, *, status="playing", seq=1):
    db.add(PlaybackReceipt(event_id=str(uuid4()), task_id=task.id, device_id=device_id,
                           ack_seq=seq, status=status, received_at=task.created_at + timedelta(milliseconds=delay)))


def groups(payload):
    return {item["source"]: item for item in payload["items"]}


def expected(source, tasks, samples, expired, p50, p95):
    return {"source": source, "reply_tasks": tasks, "sample_count": samples,
            "expired_without_play_count": expired, "p50_ms": p50, "p95_ms": p95}


def test_playback_latency_respects_source_time_device_and_report_scope(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room_id = open_room(client, admin, "latency-owner")
    _, other_web, other_android, outside_room = open_room(client, admin, "latency-other")
    other_room = str(uuid4())
    state = client.app.state

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return NOW.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    monkeypatch.setattr(pipeline, "utc_now", lambda: NOW)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        outsider = authenticate_token(db, other_android, state.settings)
        current_device, original_device = add_devices(db, actor)
        outside_device, _ = add_devices(db, outsider)
        db.add(Room(id=other_room, workspace_id=actor.workspace_id, room_key="second-latency-room", label="另一直播间"))
        db.flush()

        # This scene starts on Beijing March 4, while its comments arrive on March 5.
        scene = add_scene(db, actor, room_id, current_device, WINDOW + timedelta(seconds=1))
        primary_id = scene.id
        incoming = WINDOW + timedelta(days=1, seconds=1)
        for index, delay in enumerate([0, *range(200, 2000, 100), 4000]):
            task = reply(db, scene, incoming, device=original_device, status="stopped" if index == 0 else "completed")
            receipt(db, task, original_device, delay)
            if index == 9:
                receipt(db, task, original_device, 1100, seq=2)
                receipt(db, task, current_device, 20)
                receipt(db, task, original_device, -1, seq=3)
        late = reply(db, scene, incoming + timedelta(hours=2), device=original_device, status="expired")
        expired_id = late.id
        receipt(db, late, original_device, 12_000)
        future = reply(db, scene, NOW - timedelta(seconds=1), device=original_device, status="failed")
        receipt(db, future, original_device, 2000)
        receipt(db, future, original_device, 10, status="accepted", seq=2)
        reply(db, scene, NOW + timedelta(seconds=10), device=original_device, status="queued")
        reply(db, scene, incoming, device=original_device, status="expired", kind="narration", source="internal_narration")

        demo = add_scene(db, actor, room_id, current_device, WINDOW + timedelta(hours=2), source="fixture")
        receipt(db, reply(db, demo, incoming), current_device, 600)
        other = add_scene(db, actor, other_room, current_device, WINDOW + timedelta(days=5))
        receipt(db, reply(db, other, incoming + timedelta(days=5)), current_device, 3900)
        legacy = add_scene(db, actor, room_id, current_device, WINDOW - timedelta(milliseconds=1))
        receipt(db, reply(db, legacy, WINDOW), current_device, 1200)

        shadow = add_scene(db, actor, room_id, current_device, WINDOW + timedelta(hours=3), mode="shadow")
        shadow_id = shadow.id
        receipt(db, reply(db, shadow, incoming), current_device, 50)
        foreign = add_scene(db, outsider, outside_room, outside_device, WINDOW + timedelta(hours=4))
        receipt(db, reply(db, foreign, incoming), outside_device, 60)

    merchant_path = "/reports/playback-latency"
    selected_response = send(client, "GET", f"{merchant_path}?room_id={room_id}", web)
    selected = data(selected_response)
    assert selected_response.headers["Cache-Control"] == "private, no-store"
    assert selected["as_of"] == NOW.isoformat() and selected["window_start"] == WINDOW.isoformat()
    assert groups(selected) == {
        "douyinlive": expected("douyinlive", 22, 20, 1, 1000, 1900),
        "fixture": expected("fixture", 1, 1, 0, 600, 600),
    }
    assert [(day["day"], groups(day)["douyinlive"]["sample_count"]) for day in selected["days"]] == [("2026-03-04", 20)]
    assert groups(data(send(client, "GET", merchant_path, web)))["douyinlive"] == expected("douyinlive", 23, 21, 1, 1100, 3900)
    assert groups(data(send(client, "GET", f"{merchant_path}?range_days=30&room_id={room_id}", web)))["douyinlive"]["sample_count"] == 21
    assert groups(data(send(client, "GET", merchant_path, other_web)))["douyinlive"] == expected("douyinlive", 1, 1, 0, 60, 60)
    assert send(client, "GET", f"{merchant_path}?room_id={outside_room}", web).status_code == 404
    assert send(client, "GET", merchant_path + "?range_days=10", web).status_code == 422

    admin_path = "/admin/analytics/playback-latency"
    assert send(client, "GET", admin_path, web).status_code == 403
    own_admin_response = send(client, "GET", f"{admin_path}?user_id={owner['id']}", admin)
    own_admin = data(own_admin_response)
    assert own_admin_response.headers["Cache-Control"] == "private, no-store"
    assert groups(own_admin)["douyinlive"] == expected("douyinlive", 23, 21, 1, 1100, 3900)
    assert groups(data(send(client, "GET", admin_path, admin)))["douyinlive"]["sample_count"] == 22
    diagnostic = data(send(client, "GET", f"/app/sessions/{primary_id}/diagnostics", android))
    assert diagnostic["reply_latency"] == groups(selected)["douyinlive"]
    expired_trace = next(trace for trace in diagnostic["traces"] if trace["task_id"] == expired_id)
    assert expired_trace["playing_at"] is None and expired_trace["receive_to_play_ms"] is None
    assert data(send(client, "GET", f"/app/sessions/{shadow_id}/diagnostics", android))["reply_latency"] is None
    detail = send(client, "GET", f"/admin/analytics/sessions/{primary_id}", admin)
    assert data(detail)["pipeline"]["reply_latency"] == groups(selected)["douyinlive"]
    assert "private-" not in detail.text


def test_empty_playback_latency_has_no_percentile(real_source_client):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, web, _, _ = open_room(client, admin, "empty-latency")
    result = data(send(client, "GET", "/reports/playback-latency", web))
    assert groups(result) == {source: expected(source, 0, 0, 0, None, None) for source in ("douyinlive", "fixture")}
    assert result["days"] == []
