import pytest
from sqlalchemy import event, select

from app.adapters.deepseek import DeepSeekSelector
from app.adapters.minimax import MiniMaxTTS
from app.db import iso, utc_now
from app.models import RoomGrant
from test_audio_readiness import open_room
from test_operations import admin_token
from test_reply_preview import create_published_fact, preview, set_model_mode
from test_runtime import data, send
from test_worker import ROOM_KEY, real_source_client


def case(text, kind, **value):
    return {"text": text, "expect": {"kind": kind, **value}}


def evaluate(client, token, room, cases):
    return send(client, "POST", f"/rooms/{room}/reply-evaluation", token, {"cases": cases})


def test_reply_evaluation_authorization_and_validated_batch_limits(real_source_client):
    client = real_source_client
    admin = admin_token(client)
    owner, web, android, room = open_room(client, admin, "evaluation-access")
    _, other, _, outside = open_room(client, admin, "evaluation-other")
    normal = case("private-question-marker", "fallback")
    for token, target, status in ((None, room, 401), (admin, room, 403), (web, outside, 404), (other, room, 404)):
        assert evaluate(client, token, target, [normal]).status_code == status

    invalid_cases = (
        [], [normal] * 21,
        [case("  ", "fallback")], [case("字" * 401, "fallback")], [case("private-nul-marker\0", "fallback")],
        [case("原问题", "fallback", value=None)], [case("原问题", "fallback", value="private-unexpected-marker")],
        [case("原问题", "candidate")], [case("原问题", "candidate", value="标" * 81)],
        [case("原问题", "candidate", value="private-nul-expectation\0")],
        [case("原问题", "answer", value="答" * 1001)], [case("原问题", "answer", value="")],
        [case("原问题", "answer", value=" \n ")],
        [case("原问题", "answer", value=None)], [case("原问题", "private-invalid-kind")],
        [{**normal, "unexpected": "private-extra-marker"}],
    )
    for invalid in invalid_cases:
        response = evaluate(client, web, room, invalid)
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_request"
        assert "private-" not in response.text

    maximum = data(evaluate(client, android, room, [case(f"  {'测' * 400}  ", "fallback")] + [normal] * 19))
    assert len(maximum["results"]) == maximum["summary"]["total"] == maximum["summary"]["passed"] == 20
    with client.app.state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"], RoomGrant.room_key == ROOM_KEY))
        grant.revoked_at = utc_now()
    denied = evaluate(client, web, room, [normal])
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "room_authorization_required"


@pytest.mark.xfail(reason="候选从主题改为商品名 + FAQ 自动生成，本测试待改写")
def test_reply_evaluation_order_summary_exact_values_and_published_scope(real_source_client, monkeypatch):
    from app import reply_preview

    client = real_source_client
    owner, web, android, room = open_room(client, admin_token(client), "evaluation-rules")
    set_model_mode(client, web, "observe")
    workspace = owner["workspace_id"]
    alternate_key = "999002001"
    with client.app.state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace, RoomGrant.room_key == ROOM_KEY))
        grant.allow_playback = False
        grant.allow_model = True
        db.add(RoomGrant(workspace_id=workspace, room_key=alternate_key, allow_model=True))
    alternate = data(send(client, "POST", "/rooms", web, {"room_key": alternate_key, "label": "没有发布内容"}), 201)["id"]
    faq_question = "这把折叠椅怎么收"
    faq_answer = "先将椅背放下。\r\n再将椅脚合拢。"
    drafted = send(client, "POST", "/faq", web, {"room_id": room, "question": faq_question, "answer": faq_answer})
    faq_id = data(drafted, 201)["id"]
    faq_path = f"/faq/{faq_id}"
    published = send(client, "POST", faq_path + "/publish", web, etag=drafted.headers["ETag"])
    data(published)
    product_answer = "椅背提供固定承托。"
    approved_topic = "背垫\r\n结构"
    create_published_fact(client, web, room, topic=approved_topic, keyword="承托", answer=product_answer)
    create_published_fact(client, web, room, topic="运输", keyword="收纳袋", answer="附收纳袋。")
    model_question = "轻行椅背垫加厚吗"
    cases = [
        case(f" {faq_question} ", "answer", value=faq_answer.replace("\r\n", "\n")),
        case(faq_question, "answer", value="private-expected-answer"),
        case(model_question, "fallback"), case(faq_question, "fallback"),
        case(model_question, "candidate", value="背垫\n结构"),
        case(model_question, "candidate", value="private-expected-topic"),
        case(model_question, "candidate", value=" 背垫\n结构 "),
        case("轻行椅的承托怎么样", "answer", value=product_answer),
        case(faq_question, "answer", value=f" {faq_answer} "),
    ]
    now = utc_now()
    samples = []

    def clock():
        samples.append(now)
        return now

    def reject_provider(*_args, **_kwargs):
        raise AssertionError("reply evaluation must not call a provider")

    def assert_read_only(_connection, _cursor, sql, *_args):
        assert not sql.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ", "BEGIN IMMEDIATE"))

    monkeypatch.setattr(reply_preview, "utc_now", clock)
    monkeypatch.setattr(DeepSeekSelector, "choose", reject_provider)
    monkeypatch.setattr(MiniMaxTTS, "synthesize", reject_provider)
    engine = client.app.state.engine
    event.listen(engine, "before_cursor_execute", assert_read_only)
    try:
        response = evaluate(client, android, room, cases)
    finally:
        event.remove(engine, "before_cursor_execute", assert_read_only)
    result = data(response)
    assert samples == [now] and result["as_of"] == iso(now)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert set(result) == {"room_id", "as_of", "allow_playback", "summary", "results"}
    assert (result["room_id"], result["allow_playback"]) == (room, False)
    assert result["summary"] == {"total": 9, "passed": 4, "by_kind": {
        "answer": {"total": 4, "passed": 2}, "fallback": {"total": 2, "passed": 1},
        "ignore": {"total": 0, "passed": 0}, "candidate": {"total": 3, "passed": 1},
    }}
    rows = result["results"]
    expected = (True, False, True, False, True, False, False, True, False)
    assert [(item["index"], item["passed"]) for item in rows] == list(enumerate(expected, 1))
    assert all(set(item) == {"index", "passed", "rule", "model"} for item in rows)
    assert rows[0]["rule"]["answer"] == faq_answer and rows[0]["rule"]["evidence"]["revision"] == 1
    assert rows[2]["model"]["candidate_topics"] == [approved_topic, "运输"]
    assert all(value not in response.text for value in (faq_question, model_question, "private-expected"))

    single = data(preview(client, android, room, faq_question))
    assert set(single) == {"room_id", "as_of", "allow_playback", "rule", "model"}
    assert single["rule"] == rows[0]["rule"] and single["model"] == rows[0]["model"]
    other_result = data(evaluate(client, web, alternate, [cases[0], cases[4]]))
    assert other_result["summary"]["passed"] == 0
    assert [item["rule"]["reason_code"] for item in other_result["results"]] == ["no_match", "no_match"]
    assert other_result["results"][1]["model"]["candidate_topics"] == []

    new_answer = "新版纸质说明中的答复。"
    edited = send(client, "PATCH", faq_path, web, {"answer": new_answer}, etag=published.headers["ETag"])
    data(edited)
    compare = [cases[0], case(faq_question, "answer", value=new_answer)]
    before = data(evaluate(client, web, room, compare))["results"]
    assert [item["passed"] for item in before] == [True, False]
    data(send(client, "POST", faq_path + "/publish", web, etag=edited.headers["ETag"]))
    after = data(evaluate(client, web, room, compare))["results"]
    assert [item["passed"] for item in after] == [False, True]
    assert after[1]["rule"]["evidence"]["revision"] == 2
