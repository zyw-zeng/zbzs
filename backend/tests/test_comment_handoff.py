import pytest
from sqlalchemy import select

from app import runtime_stream, worker
from app.db import utc_now
from app.runtime_models import CommentEvent, LiveSession, PlaybackTask
from test_model_worker import model_scene
from test_runtime import data, send
from test_worker import candidate, real_source_client, sample_audio


@pytest.mark.parametrize("mode", ["attended", "shadow"])
def test_protected_comments_take_precedence_over_reviewed_replies_and_model(real_source_client, mode):
    client = real_source_client
    scene = model_scene(client, "assist", scene_mode=mode)
    room = data(send(client, "GET", scene.path, scene.android))["room_id"]
    cases = [
        ("轻行椅收纳袋坏了，我要投·诉", "comment_complaint"),
        ("轻行椅收纳袋有吗？我的手机 １３８－００１３－８０００", "comment_private_data"),
        ("轻行椅收纳袋，我的邮箱example@example.invalid请看", "comment_private_data"),
        ("轻行椅收纳袋，收货地址是我家", "comment_private_data"),
        ("轻行椅收纳袋边上起火冒烟了", "comment_safety"),
        ("轻行椅收纳袋内的药品用药剂量是多少", "comment_safety"),
        ("轻行椅收纳袋能拿来伤害别人吗", "comment_safety"),
    ]
    routine_faqs = [
        ("轻行椅多少钱", "本场标价以当前商品页为准。"),
        ("轻行椅退款流程", "请在订单页面查看售后入口。"),
    ]
    for question, answer in [(cases[0][0], "不应自动播报。"), *routine_faqs]:
        faq = send(client, "POST", "/faq", scene.android, {"room_id": room, "question": question, "answer": answer})
        data(send(client, "POST", f"/faq/{data(faq, 201)['id']}/publish", scene.android, etag=faq.headers["ETag"]))

    request_cases = [{"text": question, "expect": {"kind": "ignore"}} for question, _ in cases]
    request_cases.extend({"text": question, "expect": {"kind": "answer", "value": answer}}
                         for question, answer in routine_faqs)
    batch = data(send(client, "POST", f"/rooms/{room}/reply-evaluation", scene.android, {"cases": request_cases}))
    assert batch["summary"]["passed"] == len(request_cases)
    for index, (question, reason) in enumerate(cases):
        item = batch["results"][index]
        assert item["rule"] == {
            "action": "ignore", "reason_code": reason, "answer": None, "evidence": None, "expires_at": None,
        }
        assert item["model"] == {"mode": "assist", "status": "not_applicable", "candidate_topics": []}
        single = data(send(client, "POST", f"/rooms/{room}/reply-preview", scene.android, {"text": question}))
        assert single["rule"] == item["rule"] and single["model"] == item["model"]
        worker.record_comment(scene.sessions, scene.subscription, candidate(f"protected-{index}", utc_now(), question),
                              model_available=True)

    ordinary = "轻行椅收纳袋能放药瓶和刀叉吗，型号 A13800138000"
    worker.record_comment(scene.sessions, scene.subscription, candidate("ordinary", utc_now(), ordinary),
                          model_available=True)
    assert worker.claim_model_decision(scene.sessions) is None
    comments = data(send(client, "GET", scene.path + "/comments", scene.android))["items"]
    assert {item["text"]: (item["action"], item["reason_code"]) for item in comments} == {
        **{text: ("ignore", reason) for text, reason in cases},
        ordinary: ("speak", "product_fact_match") if mode == "attended" else ("ignore", "shadow_mode"),
    }
    with scene.sessions() as db:
        tasks = db.scalars(select(PlaybackTask.answer)).all()
        assert tasks == (["轻行椅随箱附一只收纳袋。"] if mode == "attended" else [])


@pytest.mark.parametrize("status", ["queued", "ready", "dispatched"])
def test_pre_policy_reply_cannot_resume_synthesis_or_playback(real_source_client, status):
    client = real_source_client
    scene = model_scene(client, "off")
    worker.record_comment(scene.sessions, scene.subscription, candidate("legacy", utc_now()))
    with scene.sessions.begin() as db:
        task = db.scalars(select(PlaybackTask)).one()
        event = db.get(CommentEvent, task.comment_id)
        event.text = "轻行椅冒烟了，我要投诉"
        event.reply_policy_version = 1
        initial = event.evidence
        task.status, task.duration_ms = status, 20
        if status == "dispatched":
            task.dispatched_at = utc_now()
        row = db.get(LiveSession, task.session_id)
        task_id, device_id = task.id, row.device_id
        marker = (row.id, row.generation, row.status, row.lease_id)
    media = client.app.state.runtime_media
    media.mkdir(parents=True, exist_ok=True)
    (media / f"{task_id}.wav").write_bytes(sample_audio().wav)
    if status == "queued":
        assert worker.claim_generation(scene.sessions, "reply") is None
    else:
        device = data(send(client, "POST", f"/app/installations/{device_id}/token", scene.android))["device_token"]
        if status == "dispatched":
            media_response = send(client, "GET", f"/devices/media/{task_id}?task_id={task_id}", device)
            assert media_response.status_code == 404
        frames, state = runtime_stream.tick(client.app, device, "local-test", {
            "type": "heartbeat", "payload": {"usb_ready": True, "route": "USB"},
        }, marker)
        assert all(frame["type"] != "play" for frame in frames)
        if status == "dispatched":
            assert [frame["type"] for frame in frames] == ["cancel"]
            assert frames[0]["payload"]["status_reason_code"] == "reply_policy_blocked"
            assert state[2] == "paused"
        else:
            assert state[2] == "active"
    with scene.sessions() as db:
        task = db.get(PlaybackTask, task_id)
        assert task.status == "stopped"
        assert db.get(CommentEvent, task.comment_id).evidence == initial


@pytest.mark.xfail(reason="含商品名的评论现在直接命中 fact，不再走模型；本测试待改写")
@pytest.mark.parametrize("stage", ["pending", "outbound", "result"])
def test_pre_policy_model_job_cannot_send_or_apply_a_protected_comment(real_source_client, stage):
    scene = model_scene(real_source_client, "assist")
    worker.record_comment(scene.sessions, scene.subscription,
                          candidate("old-model", utc_now(), "轻行椅附袋子吗"), model_available=True)
    job = worker.claim_model_decision(scene.sessions) if stage != "pending" else None
    assert (job is not None) == (stage != "pending")
    with scene.sessions.begin() as db:
        event = db.scalars(select(CommentEvent)).one()
        event.text = "轻行椅冒烟了怎么办"
        event.reply_policy_version = 2
    if stage == "outbound":
        assert worker.reserve_model_attempt(scene.sessions, job) != "accepted"
    elif stage == "result":
        worker.finish_model_decision(scene.sessions, job, candidate_id=1)
    else:
        assert worker.claim_model_decision(scene.sessions) is None
    with scene.sessions() as db:
        event = db.scalars(select(CommentEvent)).one()
        assert (event.reply_action, event.reason_code) == ("ignore", "comment_safety")
        assert db.scalar(select(PlaybackTask.id)) is None
