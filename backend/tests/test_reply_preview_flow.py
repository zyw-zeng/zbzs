import pytest
from sqlalchemy import func, select

from app import worker
from app.db import utc_now
from app.runtime_models import CommentEvent, PlaybackTask
from test_model_worker import model_scene
from test_runtime import data, send
from test_worker import APPROVED_ANSWER, PLATFORM_SESSION_ID, QUESTION, candidate, provision, real_source_client


def test_room_preview_and_subsequent_shadow_comments_use_same_published_reply(real_source_client):
    client = real_source_client
    android, _, scene_id = provision(client, mode="shadow")
    scene_path = f"/app/sessions/{scene_id}"
    room_id = data(send(client, "GET", scene_path, android))["room_id"]
    data(send(client, "POST", f"{scene_path}/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    preview_path = f"/rooms/{room_id}/reply-preview"

    def preview(text):
        return data(send(client, "POST", preview_path, android, {"text": text}))

    def shadow_comment(message_id):
        assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
        worker.record_comment(sessions, subscription, candidate(message_id, utc_now()))
        with sessions() as db:
            event = db.scalar(select(CommentEvent).where(CommentEvent.session_id == scene_id,
                                                         CommentEvent.source_message_id == message_id))
            assert event and event.reason_code == "shadow_mode" and event.reply_action == "ignore"
            return event.evidence

    initial = preview(f" {QUESTION} ")
    assert initial["room_id"] == room_id and initial["rule"]["answer"] == APPROVED_ANSWER
    old_evidence = shadow_comment("shadow-original-version")
    assert old_evidence == initial["rule"]["evidence"]
    assert preview("这个问题只用于试算")["rule"]["reason_code"] == "no_match"

    faq_path = f"/faq/{old_evidence['id']}"
    faq = send(client, "GET", faq_path, android)
    replacement = "样品可以直接折叠收纳。"
    draft = send(client, "PATCH", faq_path, android, {"answer": replacement}, etag=faq.headers["ETag"])
    assert data(draft)["draft_revision"] == 2
    before_publish = preview(QUESTION)["rule"]
    assert before_publish["answer"] == APPROVED_ANSWER and before_publish["evidence"] == old_evidence
    assert shadow_comment("shadow-draft-unpublished") == old_evidence

    data(send(client, "POST", faq_path + "/publish", android, etag=draft.headers["ETag"]))
    current = preview(QUESTION)["rule"]
    assert current["answer"] == replacement and current["evidence"]["revision"] == 2
    assert shadow_comment("shadow-new-publication") == current["evidence"]

    with sessions() as db:
        comments = db.execute(select(CommentEvent.source_message_id, CommentEvent.evidence)
                              .where(CommentEvent.session_id == scene_id)).all()
        assert dict(comments) == {
            "shadow-original-version": old_evidence,
            "shadow-draft-unpublished": old_evidence,
            "shadow-new-publication": current["evidence"],
        }
        assert db.scalar(select(func.count()).select_from(PlaybackTask).where(PlaybackTask.session_id == scene_id)) == 0


@pytest.mark.xfail(reason="候选从主题改为商品名，本测试待改写")
def test_preview_candidates_match_worker_admission_without_creating_model_job(real_source_client):
    client = real_source_client
    scene = model_scene(client, "observe", scene_mode="shadow")
    room = data(send(client, "GET", scene.path, scene.android))["room_id"]
    draft = send(client, "POST", "/products", scene.android, {
        "room_id": room, "product": "轻行椅", "fact": "收纳袋随椅发货。",
    })
    fact_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/products/{fact_id}/publish", scene.android, etag=draft.headers["ETag"]))
    preview_path = f"/rooms/{room}/reply-preview"
    text = "轻行椅附袋子吗"
    preview = data(send(client, "POST", preview_path, scene.android, {"text": text}))
    assert preview["rule"]["reason_code"] == "no_match"
    assert preview["model"] == {"mode": "observe", "status": "eligible", "candidate_topics": ["袋子", "包装"]}
    assert worker.claim_model_decision(scene.sessions) is None

    assert worker.maintain_source(scene.sessions, scene.subscription, PLATFORM_SESSION_ID)
    worker.record_comment(scene.sessions, scene.subscription, candidate("later-model-question", utc_now(), text),
                          model_available=True)
    job = worker.claim_model_decision(scene.sessions)
    assert job and [entry["topic"] for entry in job.choices] == preview["model"]["candidate_topics"]
    worker.finish_model_decision(scene.sessions, job, candidate_id=None)
    rows = data(send(client, "GET", scene.path + "/comments", scene.android))["items"]
    assert len(rows) == 1 and rows[0]["reason_code"] == "model_abstained"
    with scene.sessions() as db:
        assert db.scalar(select(PlaybackTask.id)) is None
