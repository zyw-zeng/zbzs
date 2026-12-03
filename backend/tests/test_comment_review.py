from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import jwt

from app import runtime_reports
from app.retention import clean_comments
from app.runtime_models import CommentEvent
from app.security import authenticate_token
from test_audio_readiness import open_room
from test_playback_latency import add_devices, add_scene
from test_runtime import data, login, send
from test_worker import real_source_client


def test_merchant_comment_review_pages_older_retained_misses_for_one_session(real_source_client, monkeypatch):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    _, web, android, room = open_room(client, admin, "review-owner")
    _, other_web, other_android, other_room = open_room(client, admin, "review-other")
    state = client.app.state
    cutoff = datetime(2026, 8, 18, 4, tzinfo=UTC)
    current = cutoff

    class ReportClock(datetime):
        @classmethod
        def now(cls, zone):
            return current.astimezone(zone)

    monkeypatch.setattr(runtime_reports, "datetime", ReportClock)

    def comment(db, scene_id, received_at, *, source="fixture", reason="no_match", action="fallback", text="review comment",
                event_id=None):
        record_id = event_id or str(uuid4())
        db.add(CommentEvent(id=record_id, session_id=scene_id, source=source, received_at=received_at,
                            decision="shadow", text=text, reply_action=action, reason_code=reason,
                            evidence={"id": "private-evidence"}, source_message_id="source-" + record_id))
        return record_id

    started = cutoff - timedelta(hours=1)
    older = cutoff - timedelta(minutes=20)
    cleared_at = cutoff - timedelta(minutes=40)
    with state.session_factory.begin() as db:
        actor = authenticate_token(db, android, state.settings)
        other = authenticate_token(db, other_android, state.settings)
        device, _ = add_devices(db, actor)
        other_device, _ = add_devices(db, other)
        scene = add_scene(db, actor, room, device, started, source="fixture", mode="shadow")
        alternate = add_scene(db, actor, room, device, started, source="fixture")
        foreign = add_scene(db, other, other_room, other_device, started, source="fixture")
        scene_id, other_id, foreign_id = scene.id, alternate.id, foreign.id
        # Misses older than the existing report's recent-decision preview remain reviewable.
        for i in range(25):
            comment(db, scene_id, cutoff - timedelta(seconds=i + 1), reason="faq_match", action="speak")
        for reason in ("source_unverified", "shadow_mode", "ambiguous_faq", "fact_expired", "duplicate_question",
                       "model_timeout", "model_unavailable", "model_sensitive_input"):
            comment(db, scene_id, cutoff, reason=reason)
        comment(db, scene_id, cutoff, action="ignore")
        for alien in ("douyinlive", "internal_narration"):
            comment(db, scene_id, cutoff, source=alien)
        comment(db, foreign_id, cutoff, text="foreign-comment")
        first_id = comment(db, scene_id, older, reason="model_abstained", text="  retained original comment  ", event_id="tie-z")
        second_id = comment(db, scene_id, older, event_id="tie-a")
        cleared_id = comment(db, scene_id, cleared_at, text="original content slated for erasure")

    def fetch(session_id=scene_id, *, token=web, path_prefix="/reports", **parameters):
        path = f"{path_prefix}/sessions/{session_id}/comment-review?{urlencode(parameters)}"
        return send(client, "GET", path, token)

    recent = data(send(client, "GET", f"/reports/sessions/{scene_id}", web))["comment_decisions"]
    assert not {first_id, second_id, cleared_id}.intersection(row["id"] for row in recent)
    assert fetch(token=None).status_code == 401
    assert fetch(token=admin).status_code == 403
    assert fetch(token=admin, path_prefix="/admin/analytics").status_code == 404
    assert fetch(foreign_id).status_code == fetch(token=other_web).status_code == 404
    assert fetch(limit=51).status_code == 422
    response = fetch(limit=1)
    first = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert set(first) == {"session_id", "room_id", "items", "next_cursor"}
    assert (first["session_id"], first["room_id"]) == (scene_id, room)
    assert first["items"] == [{"id": first_id, "text": "  retained original comment  ",
                               "received_at": older.isoformat(), "reason_code": "model_abstained"}]
    cursor = first["next_cursor"]
    assert cursor and fetch(other_id, cursor=cursor).status_code == 422
    assert fetch(cursor=cursor + "invalid").status_code == 422
    assert "private-evidence" not in response.text and "foreign-comment" not in response.text

    with state.session_factory() as db:
        assert clean_comments(db, cutoff - timedelta(minutes=30), apply=True) == 1
    current += timedelta(seconds=4)
    with state.session_factory.begin() as db:
        late = comment(db, scene_id, current, text="newly received")

    second = data(fetch(cursor=cursor, limit=1))
    second_marker = jwt.decode(second["next_cursor"], options={"verify_signature": False})
    assert second_marker["as_of"] == cutoff.isoformat()
    last = data(fetch(cursor=second["next_cursor"], limit=1))
    assert second["items"] == [{"id": second_id, "text": "review comment", "received_at": older.isoformat(),
                                "reason_code": "no_match"}]
    assert last["items"] == [{"id": cleared_id, "text": None, "received_at": cleared_at.isoformat(),
                              "reason_code": "no_match"}]
    assert last["next_cursor"] is None
    fresh = data(fetch())
    assert [item["id"] for item in fresh["items"]] == [late, first_id, second_id, cleared_id]
    assert data(fetch(other_id))["items"] == []
