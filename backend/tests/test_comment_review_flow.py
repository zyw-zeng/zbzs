from uuid import uuid4

from sqlalchemy import func, select

from app import worker
from app.db import utc_now
from app.runtime_models import PlaybackTask
from test_runtime import data, login, send
from test_worker import PLATFORM_SESSION_ID, ROOM_KEY, candidate, real_source_client


def test_review_draft_reaches_android_and_affects_only_new_decisions_after_publish(real_source_client):
    client = real_source_client
    admin = login(client, "platform-admin", "local-worker-admin-only", "web")
    user = data(send(client, "POST", "/admin/users", admin, {
        "username": "review-merchant", "workspace_name": "评论复盘联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, user["username"], user["initial_password"], "web")
    android = login(client, user["username"], user["initial_password"], "android")
    room = data(send(client, "POST", "/rooms", web, {"room_key": ROOM_KEY, "label": "样品直播间"}), 201)
    installation = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "联调 Android",
    }), 201)
    scene = data(send(client, "POST", "/app/sessions", android, {
        "room_id": room["id"], "device_id": installation["id"], "mode": "shadow",
    }), 201)
    scene_id = scene["id"]
    data(send(client, "POST", f"/app/sessions/{scene_id}/controls", android, {
        "action": "start", "expected_generation": 0,
    }), 202)
    sessions = client.app.state.session_factory
    subscription = worker.claim_source(sessions)
    assert subscription and worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)

    question = "样品使用几号电池"
    worker.record_comment(sessions, subscription, candidate("first-unknown", utc_now(), question))
    detail = f"/reports/sessions/{scene_id}"
    review = detail + "/comment-review"
    first_page = data(send(client, "GET", review, web))
    assert first_page["room_id"] == room["id"]
    assert len(first_page["items"]) == 1
    missed = first_page["items"][0]
    assert (missed["text"], missed["reason_code"]) == (question, "no_match")

    payload = {"room_id": first_page["room_id"], "question": question, "answer": "样品使用两节五号电池。"}
    draft = send(client, "POST", "/faq", web, payload, key="review-draft")
    faq = data(draft, 201)
    assert data(send(client, "POST", "/faq", web, payload, key="review-draft"), 201)["id"] == faq["id"]
    shared = data(send(client, "GET", f"/faq?room_id={room['id']}", android))["items"]
    assert len(shared) == 1 and shared[0]["published_revision"] is None
    worker.record_comment(sessions, subscription, candidate("draft-still-unknown", utc_now(), question))
    assert len(data(send(client, "GET", review, web))["items"]) == 2

    data(send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"]))
    worker.record_comment(sessions, subscription, candidate("published-known", utc_now(), question))
    report = data(send(client, "GET", detail, web))
    match = next(item for item in report["comment_decisions"] if item["reason_code"] == "shadow_mode")
    assert match["evidence"]["id"] == faq["id"] and match["evidence"]["revision"] == 1
    remaining = data(send(client, "GET", review, web))["items"]
    assert len(remaining) == 2 and any(item["id"] == missed["id"] for item in remaining)
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(PlaybackTask).where(PlaybackTask.session_id == scene_id)) == 0
