from datetime import timedelta

from sqlalchemy import event, select

from app.adapters.deepseek import DeepSeekSelector
from app.adapters.douyinlive import DouyinLiveAdapter
from app.adapters.minimax import MiniMaxTTS
from app.db import iso, utc_now
from app.models import RoomGrant
from test_audio_readiness import open_room
from test_operations import admin_token
from test_runtime import data, send
from test_worker import ROOM_KEY, real_source_client


def preview(client, token, room, text):
    return send(client, "POST", f"/rooms/{room}/reply-preview", token, {"text": text})


def create_published_fact(client, token, room, *, topic, keyword, answer, expires_at=None):
    payload = {"room_id": room, "product": "轻行椅", "topic": topic, "keywords": [keyword],
               "answer": answer, "expires_at": expires_at}
    draft = send(client, "POST", "/knowledge", token, payload)
    fact_id = data(draft, 201)["id"]
    data(send(client, "POST", f"/knowledge/{fact_id}/publish", token, etag=draft.headers["ETag"]))
    return fact_id


def set_model_mode(client, token, mode):
    current = send(client, "GET", "/settings", token)
    data(send(client, "PATCH", "/settings", token, {"reply_model_mode": mode}, etag=current.headers["ETag"]))


def test_reply_preview_scope_validation_and_immutable_faq(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "reply-preview-owner")
    _, outsider, _, outside_room = open_room(client, admin, "reply-preview-outsider")
    question = "这把椅子可以折叠吗"
    answer = "可折叠后收纳。"
    path = f"/rooms/{room}/reply-preview"

    assert preview(client, None, room, question).status_code == 401
    assert preview(client, admin, room, question).status_code == 403
    for token, target in ((outsider, room), (web, outside_room), (web, "absent")):
        rejected = preview(client, token, target, question)
        assert rejected.status_code == 404 and rejected.json()["error"]["code"] == "resource_not_found"
    for invalid in ({"text": " "}, {"text": "长" * 401}, {"text": "private-null-payload\0"},
                    {"text": question, "extra": "private-invalid-payload"}):
        rejected = send(client, "POST", path, web, invalid)
        assert rejected.status_code == 422 and "private-" not in rejected.text
    assert data(preview(client, web, room, " " + "文" * 400 + " "))["rule"]["reason_code"] == "no_match"

    payload = {"room_id": room, "question": question, "answer": answer}
    draft = send(client, "POST", "/faq", web, payload)
    faq = data(draft, 201)
    assert data(preview(client, web, room, question))["rule"]["reason_code"] == "no_match"
    published = send(client, "POST", f"/faq/{faq['id']}/publish", web, etag=draft.headers["ETag"])
    data(published)
    update = send(client, "PATCH", f"/faq/{faq['id']}", android, {"answer": "未发布的答案。"},
                  etag=published.headers["ETag"])
    data(update)

    response = preview(client, android, room, f"  {question}  ")
    result = data(response)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert set(result) == {"room_id", "as_of", "allow_playback", "rule", "model"}
    assert (result["room_id"], result["allow_playback"]) == (room, True)
    assert result["rule"] == {"action": "speak", "reason_code": "faq_match", "answer": answer,
                              "evidence": {"type": "faq", "id": faq["id"], "revision": 1, "publication_epoch": 0},
                              "expires_at": None}
    assert result["model"] == {"mode": "off", "status": "not_applicable", "candidate_topics": []}
    assert question not in response.text and "未发布的答案。" not in response.text

    duplicate = send(client, "POST", "/faq", android, {**payload, "answer": "另一条已发布答复。"})
    other_id = data(duplicate, 201)["id"]
    data(send(client, "POST", f"/faq/{other_id}/publish", android, etag=duplicate.headers["ETag"]))
    ambiguous = data(preview(client, web, room, question))
    assert ambiguous["rule"] == {"action": "handoff", "reason_code": "ambiguous_faq", "answer": None,
                                 "evidence": None, "expires_at": None}
    with client.app.state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.revoked_at = utc_now()
    rejected = preview(client, web, room, question)
    assert rejected.status_code == 403 and rejected.json()["error"]["code"] == "room_authorization_required"


def test_reply_preview_uses_product_candidates_without_provider_calls_or_database_writes(real_source_client, monkeypatch):
    from app import reply_preview

    client = real_source_client
    owner, web, _, room = open_room(client, admin_token(client), "reply-preview-model")
    now = utc_now()
    cutoff = now + timedelta(hours=2)
    latest = now
    monkeypatch.setattr(reply_preview, "utc_now", lambda: latest)
    question = "轻行椅背垫加厚吗"
    answer = "椅背提供固定承托。"
    fact = create_published_fact(client, web, room, topic="背垫结构", keyword="承托", answer=answer, expires_at=iso(cutoff))
    create_published_fact(client, web, room, topic="运输", keyword="收纳袋", answer="附收纳袋。")
    with client.app.state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant_id = grant.id
        grant.allow_playback = False

    def forbidden_external(*_args, **_kwargs):
        raise AssertionError("reply preview must not call a provider")

    for model, name in ((DeepSeekSelector, "choose"), (MiniMaxTTS, "synthesize"), (DouyinLiveAdapter, "probe")):
        monkeypatch.setattr(model, name, forbidden_external)

    def get(text):
        engine = client.app.state.engine

        def read_only(_connection, _cursor, sql, *_args):
            assert not sql.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ", "BEGIN IMMEDIATE"))

        event.listen(engine, "before_cursor_execute", read_only)
        try:
            response = preview(client, web, room, text)
            result = data(response)
            assert result["allow_playback"] is False
            return result, response.text
        finally:
            event.remove(engine, "before_cursor_execute", read_only)

    assert get(question)[0]["model"] == {"mode": "off", "status": "disabled", "candidate_topics": []}
    set_model_mode(client, web, "observe")
    assert get(question)[0]["model"] == {"mode": "observe", "status": "forbidden", "candidate_topics": []}
    with client.app.state.session_factory.begin() as db:
        db.get(RoomGrant, grant_id).allow_model = True
    reviewed, raw = get(question)
    assert reviewed["rule"]["reason_code"] == "no_match" and reviewed["rule"]["answer"] is None
    assert reviewed["model"] == {"mode": "observe", "status": "eligible", "candidate_topics": ["背垫结构", "运输"]}
    assert all(value not in raw for value in (question, answer, "承托", "收纳袋", fact))
    sensitive = "轻行椅联系人电话是什么"
    result, raw = get(sensitive)
    assert result["model"] == {"mode": "observe", "status": "model_sensitive_input", "candidate_topics": []}
    assert sensitive not in raw
    assert get("别的产品能做什么")[0]["model"]["status"] == "no_candidate"

    set_model_mode(client, web, "assist")
    matched, _ = get("轻行椅的承托怎么样")
    rule = matched["rule"]
    assert (rule["action"], rule["reason_code"], rule["answer"], rule["expires_at"]) == ("speak", "product_fact_match", answer, iso(cutoff))
    assert rule["evidence"]["id"] == fact and rule["evidence"]["revision"] == 1
    assert rule["evidence"]["product"] == "轻行椅" and rule["evidence"]["topic"] == "背垫结构"
    assert matched["model"] == {"mode": "assist", "status": "not_applicable", "candidate_topics": []}
    latest = cutoff
    expired, _ = get("轻行椅的承托怎么样")
    assert expired["rule"]["reason_code"] == "fact_expired" and expired["rule"]["answer"] is None
    assert expired["model"]["status"] == "not_applicable"
    assert get(question)[0]["model"]["candidate_topics"] == ["运输"]
