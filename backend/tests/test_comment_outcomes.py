from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

from app import pipeline, runtime_reports
from app.models import Room
from app.runtime_models import CommentEvent
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene, receipt, reply
from test_runtime import data, login, send
from test_worker import real_source_client


OUTCOMES = ("played", "pending", "unplayed", "protected", "unmatched", "fallback", "ignored")


def bucket(source, **counts):
    return {"source": source, "received": sum(counts.values()), **dict.fromkeys(OUTCOMES, 0), **counts}


def add_event(db, scene, when, *, action=None, reason=None, decision="shadow", source=None, text="private-input"):
    event = CommentEvent(id=str(uuid4()), session_id=scene.id, source=source or scene.source, received_at=when,
                         text=text, decision=decision, reply_action=action, reason_code=reason)
    db.add(event)
    return event


def test_comment_outcomes_share_a_scoped_cutoff_and_classify_each_event_once(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    owner, web, android, room = open_room(client, admin, "outcome-owner")
    outsider, outside_web, outside_android, outside_room = open_room(client, admin, "outcome-outside")
    state = client.app.state
    cutoff = datetime(2026, 3, 10, 3, tzinfo=UTC)
    before = cutoff - timedelta(seconds=1)

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return cutoff.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)
    monkeypatch.setattr(pipeline, "utc_now", lambda: cutoff)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        other_actor = authenticate_token(db, outside_android, state.settings)
        device, original_device = add_devices(db, actor)
        other_device, _ = add_devices(db, other_actor)
        second_room = str(uuid4())
        db.add(Room(id=second_room, workspace_id=actor.workspace_id, room_key="outcomes-second", label="另一个直播间"))
        db.flush()
        recent = add_scene(db, actor, room, device, cutoff - timedelta(hours=1))
        live = add_scene(db, actor, room, device, cutoff - timedelta(hours=2))
        live.status = "active"
        demo = add_scene(db, actor, room, device, cutoff - timedelta(hours=3), source="fixture")
        shadow = add_scene(db, actor, room, device, cutoff - timedelta(hours=4), mode="shadow")
        archive = add_scene(db, actor, room, device, cutoff - timedelta(days=8))
        future = add_scene(db, actor, room, device, cutoff + timedelta(seconds=1))
        other_room = add_scene(db, actor, second_room, device, cutoff - timedelta(minutes=30))
        other = add_scene(db, other_actor, outside_room, other_device, cutoff - timedelta(minutes=30))
        live_id, recent_id, shadow_id = live.id, recent.id, shadow.id

        # Two different events, one with duplicate receipts and a former delivery device.
        completed = reply(db, live, before, device=original_device, status="stopped")
        complete_event = db.get(CommentEvent, completed.comment_id)
        complete_event.reply_action, complete_event.reason_code = "fallback", "comment_safety"
        receipt(db, completed, original_device, 800, status="completed")
        receipt(db, completed, original_device, 1000, status="completed", seq=2)
        legacy = reply(db, live, before)
        legacy.dispatched_at = None
        receipt(db, legacy, device, 500, status="completed")

        protected_task = reply(db, live, before, status="ready")
        protected_task.generation = live.generation
        protected = db.get(CommentEvent, protected_task.comment_id)
        protected.reply_action, protected.reason_code = "fallback", "comment_complaint"
        add_event(db, live, before, reason="comment_private_data")
        add_event(db, live, before, action="fallback", reason="comment_safety")

        current_model = add_event(db, live, before, decision="model_running", action="ignore")
        current_model.model_deadline = cutoff + timedelta(seconds=1)
        current_model.model_generation = live.generation
        pending_task = reply(db, live, before, device=original_device, status="accepted")
        pending_task.generation = live.generation
        awaiting = db.get(CommentEvent, pending_task.comment_id)
        awaiting.reply_action, awaiting.reason_code = "fallback", "no_match"
        receipt(db, pending_task, device, 700, status="completed")

        add_event(db, live, before, action="fallback", reason="no_match", text="")
        add_event(db, live, before, action="fallback", reason="model_abstained")
        quota = reply(db, live, before, status="failed")
        quota_event = db.get(CommentEvent, quota.comment_id)
        quota_event.reply_action, quota_event.reason_code = "fallback", "tts_quota_exhausted"

        late_task = reply(db, live, before, device=original_device)
        receipt(db, late_task, original_device, 1001, status="completed")
        early_task = reply(db, live, before, device=original_device)
        early_task.dispatched_at = before + timedelta(milliseconds=500)
        receipt(db, early_task, original_device, 400, status="completed")
        reply(db, live, before, status="queued")  # Previous generation.
        stale_task = reply(db, live, before, status="queued")
        stale_task.generation, stale_task.expires_at = live.generation, cutoff

        expired_model = add_event(db, live, before, decision="model_pending", action="ignore")
        expired_model.model_generation, expired_model.model_deadline = live.generation, cutoff
        superseded_model = add_event(db, live, before, decision="model_pending", action="ignore")
        superseded_model.model_generation, superseded_model.model_deadline = live.generation - 1, current_model.model_deadline
        future_task = reply(db, live, before)
        future_task.created_at = cutoff + timedelta(seconds=1)
        reply(db, live, before, kind="narration")

        add_event(db, live, cutoff + timedelta(milliseconds=1), action="fallback", reason="comment_safety")
        add_event(db, live, before, source="fixture", action="fallback", reason="comment_safety")
        add_event(db, live, before, source="internal_narration")
        add_event(db, demo, before, action="ignore")
        closed_task = reply(db, recent, before, status="queued")
        closed_task.generation = recent.generation
        for scene in (shadow, archive, future, other_room, other):
            add_event(db, scene, before, action="fallback", reason="comment_complaint")

    live_expected = bucket("douyinlive", played=2, pending=2, unplayed=4, protected=3, unmatched=2, fallback=1, ignored=4)
    real_total = {**live_expected, "received": live_expected["received"] + 1, "unplayed": 5}
    expected = {"items": [real_total, bucket("fixture", ignored=1)]}

    def dashboard(prefix, token, **params):
        return data(send(client, "GET", f"{prefix}/dashboard?{urlencode(params)}", token))

    first = dashboard("/reports", web, room_id=room, limit=1)
    assert first["as_of"] == cutoff.isoformat() and first["comment_outcomes"] == expected
    assert first["sessions"]["items"][0]["id"] == recent_id
    cursor = first["sessions"]["next_cursor"]
    assert cursor and "comment_outcomes" not in dashboard("/reports", web, room_id=room, limit=1, cursor=cursor)
    admin_expected = {**real_total, "received": real_total["received"] + 1, "protected": 4}
    assert dashboard("/admin/analytics", admin, user_id=owner["id"], source="douyinlive")["comment_outcomes"] == {
        "items": [admin_expected],
    }
    assert dashboard("/admin/analytics", admin, user_id=outsider["id"], source="fixture")["comment_outcomes"] == {
        "items": [bucket("fixture")],
    }
    assert dashboard("/reports", outside_web, room_id=outside_room)["comment_outcomes"] == {
        "items": [bucket("douyinlive", protected=1), bucket("fixture")],
    }
    assert "comment_outcomes" not in dashboard("/admin/analytics", admin, user_id=owner["id"], overview="true")

    for prefix, access in (("/reports", web), ("/admin/analytics", admin)):
        detail = data(send(client, "GET", f"{prefix}/sessions/{live_id}", access))
        assert detail["pipeline"]["comment_outcomes"] == {"items": [live_expected]}
    live_diagnostics = data(send(client, "GET", f"/app/sessions/{live_id}/diagnostics", android))
    assert live_diagnostics["comment_outcomes"] == {"items": [live_expected]}
    shadow_diagnostics = data(send(client, "GET", f"/app/sessions/{shadow_id}/diagnostics", android))
    assert shadow_diagnostics["comment_outcomes"] == {"items": [bucket("douyinlive", protected=1)]}
    assert send(client, "GET", f"/app/sessions/{live_id}/diagnostics", outside_android).status_code == 404
