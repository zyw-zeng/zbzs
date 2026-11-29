from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app import worker
from app.adapters.douyinlive import CommentCandidate
from app.db import utc_now
from app.models import VoiceProfile, WorkspaceSettings
from app.runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackTask
from test_runtime import data, send
from test_worker import PLATFORM_SESSION_ID, QUESTION, provision, real_source_client


def test_distinct_comments_coalesce_only_while_a_matching_reply_is_recent(real_source_client, monkeypatch):
    client = real_source_client
    android, _, session_id = provision(client)
    sessions = client.app.state.session_factory
    path = f"/app/sessions/{session_id}"
    clock = utc_now()
    with sessions.begin() as db:
        row = db.get(LiveSession, session_id)
        db.add(DeviceSignal(device_id=row.device_id, workspace_id=row.workspace_id, connection_id=str(uuid4()),
                            seen_at=clock, usb_ready=True, route="USB"))
    data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    subscription = worker.claim_source(sessions)
    assert subscription is not None and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)

    def record(message_id):
        worker.record_comment(sessions, subscription,
                              CommentCandidate(QUESTION, message_id, clock, clock, PLATFORM_SESSION_ID, True))

    def state(message_id):
        return select(CommentEvent).where(CommentEvent.session_id == session_id, CommentEvent.source_message_id == message_id)

    record("first")
    record("repeat-pending")
    record("repeat-pending")
    with sessions.begin() as db:
        first = db.scalars(state("first")).one()
        repeat = db.scalars(state("repeat-pending")).one()
        assert (repeat.decision, repeat.reply_action, repeat.reason_code) == ("duplicate_question", "ignore", "duplicate_question")
        assert repeat.evidence == first.evidence and repeat.text == first.text
        task = db.scalars(select(PlaybackTask).where(PlaybackTask.session_id == session_id)).one()
        assert task.comment_id == first.id
        task.status = "failed"

    clock += timedelta(seconds=1)
    record("retry-after-failure")
    with sessions.begin() as db:
        retry = db.scalars(state("retry-after-failure")).one()
        assert retry.decision == "queued"
        db.scalars(select(PlaybackTask).where(PlaybackTask.comment_id == retry.id)).one().status = "completed"

    record("repeat-completed")
    with sessions() as db:
        assert db.scalars(state("repeat-completed")).one().reason_code == "duplicate_question"

    clock += timedelta(seconds=8)
    with sessions.begin() as db:
        row = db.get(LiveSession, session_id)
        row.source_expires_at = clock + timedelta(seconds=10)
        row.lease_expires_at = clock + timedelta(seconds=4)
        db.get(DeviceSignal, row.device_id).seen_at = clock
    record("at-boundary")
    with sessions() as db:
        assert db.scalars(state("at-boundary")).one().decision == "queued"
        assert len(db.scalars(select(PlaybackTask).where(PlaybackTask.session_id == session_id)).all()) == 3

    faq, = data(send(client, "GET", "/faq", android))["items"]
    faq_path = f"/faq/{faq['id']}"
    etag = send(client, "GET", faq_path, android).headers["ETag"]
    revised = send(client, "PATCH", faq_path, android, {"answer": faq["answer"]}, etag=etag)
    data(revised)
    data(send(client, "POST", faq_path + "/publish", android, etag=revised.headers["ETag"]))
    record("new-publication")
    with sessions.begin() as db:
        assert db.scalars(state("new-publication")).one().decision == "queued"
        workspace = db.get(LiveSession, session_id).workspace_id
        voice = VoiceProfile(workspace_id=workspace, provider_voice_id="alternate-test-voice", label="第二音色")
        db.add(voice)
        db.flush()
        db.get(WorkspaceSettings, workspace).voice_profile_id = voice.id

    record("new-voice")
    with sessions() as db:
        assert db.scalars(state("new-voice")).one().decision == "queued"
