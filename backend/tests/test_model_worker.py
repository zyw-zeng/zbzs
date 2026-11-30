import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app import knowledge, provider_usage, worker
from app.adapters.deepseek import DeepSeekSelector
from app.db import as_utc, utc_now
from app.models import RoomGrant
from app.runtime_models import CommentEvent, DeviceSignal, LiveSession, PlaybackTask
from test_runtime import data, send
from test_worker import PLATFORM_SESSION_ID, candidate, provision, real_source_client, with_competing_sqlite_writer


def model_scene(client, mode, *, scene_mode="attended", grants_model=True):
    android, _, session_id = provision(client, mode=scene_mode)
    path = f"/app/sessions/{session_id}"
    settings = send(client, "GET", "/settings", android)
    assert data(settings)["reply_model_mode"] == "off"
    data(send(client, "PATCH", "/settings", android, {"reply_model_mode": mode}, etag=settings.headers["ETag"]))
    sessions = client.app.state.session_factory
    with sessions.begin() as db:
        live = db.get(LiveSession, session_id)
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == live.workspace_id))
        grant.allow_model = grants_model
        db.add(DeviceSignal(device_id=live.device_id, workspace_id=live.workspace_id, connection_id="local-test",
                            seen_at=utc_now(), usb_ready=True))
    payload = {"room_id": data(send(client, "GET", path, android))["room_id"], "product": "轻行椅",
               "topic": "包装", "keywords": ["收纳袋"], "answer": "轻行椅随箱附一只收纳袋。"}
    draft = send(client, "POST", "/knowledge", android, payload)
    fact_id = data(draft, 201)["id"]
    published = send(client, "POST", f"/knowledge/{fact_id}/publish", android, etag=draft.headers["ETag"])
    data(published)
    data(send(client, "POST", path + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
    subscription = worker.claim_source(sessions)
    assert worker.maintain_source(sessions, subscription, PLATFORM_SESSION_ID)
    return SimpleNamespace(android=android, path=path, sessions=sessions, subscription=subscription,
                           fact_id=fact_id, fact_tag=published.headers["ETag"])


def test_model_selects_only_published_copy_and_off_fences_pending_audio(real_source_client):
    client = real_source_client
    scene = model_scene(client, "assist")
    comment = candidate("model", utc_now() - timedelta(seconds=2), "轻行椅附袋子吗")
    worker.record_comment(scene.sessions, scene.subscription, comment, model_available=True)
    worker.record_comment(scene.sessions, scene.subscription, candidate("second", utc_now(), "轻行椅带袋子吗"), model_available=True)
    job = worker.claim_model_decision(scene.sessions)
    assert job.question == "附袋子吗"
    assert job.choices == [{"id": 1, "topic": "包装", "keywords": ["收纳袋"]}]
    worker.finish_model_decision(scene.sessions, job, candidate_id=1)
    decisions = {item["text"]: item for item in data(send(client, "GET", scene.path + "/comments", scene.android))["items"]}
    assert decisions["轻行椅带袋子吗"]["reason_code"] == "model_rate_limited"
    decision = decisions["轻行椅附袋子吗"]
    assert decision["reason_code"] == "model_selected"
    assert decision["evidence"]["id"] == scene.fact_id and decision["evidence"]["selector"] == "deepseek"
    settings = send(client, "GET", "/settings", scene.android)
    off = send(client, "PATCH", "/settings", scene.android, {"reply_model_mode": "off"}, etag=settings.headers["ETag"])
    data(off)
    data(send(client, "PATCH", "/settings", scene.android, {"reply_model_mode": "assist"}, etag=off.headers["ETag"]))
    assert worker.claim_generation(scene.sessions) is None
    with scene.sessions() as db:
        task = db.scalars(select(PlaybackTask)).one()
        assert task.answer == "轻行椅随箱附一只收纳袋。" and task.status == "stopped"
        assert as_utc(task.expires_at) == comment.received_at + timedelta(seconds=12)


def test_model_worker_http_observes_without_persisting_audio(real_source_client):
    client = real_source_client
    scene = model_scene(client, "assist", scene_mode="shadow")
    recorded = []

    def complete(request):
        posted = json.loads(request.content)
        recorded.append(json.loads(posted["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": '{"candidate_id":1}',
        }}]})

    worker.record_comment(scene.sessions, scene.subscription,
                          candidate("observe", utc_now(), "你好轻行椅附袋子吗"), model_available=True)
    selector = DeepSeekSelector("test-only", http_transport=httpx.MockTransport(complete))

    async def run_observation():
        task = asyncio.create_task(worker.classify_comments(scene.sessions, selector))
        try:
            for _ in range(30):
                with scene.sessions() as db:
                    if db.scalar(select(CommentEvent.reason_code)) == "model_observed":
                        return
                await asyncio.sleep(0.02)
            pytest.fail("影子决策未写回")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run_observation())
    assert recorded == [{"question": "附袋子吗", "candidates": [{"id": 1, "topic": "包装", "keywords": ["收纳袋"]}]}]
    with scene.sessions() as db:
        assert db.scalar(select(PlaybackTask.id)) is None
    assert data(send(client, "GET", scene.path + "/comments", scene.android))["items"][0]["reason_code"] == "model_observed"


def test_model_worker_routes_enabled_bailian_workspace_to_app_selector(real_source_client, monkeypatch):
    client = real_source_client
    scene = model_scene(client, "assist", scene_mode="shadow")
    settings = send(client, "GET", "/settings", scene.android)
    data(send(client, "PATCH", "/settings", scene.android, {"agent_provider": "bailian", "agent_app_id": "app-test-001"},
              etag=settings.headers["ETag"]))
    worker.record_comment(scene.sessions, scene.subscription,
                          candidate("bailian-route", utc_now(), "你好轻行椅附袋子吗"), model_available=True)
    job = worker.claim_model_decision(scene.sessions)
    assert job.provider == "bailian" and job.app_id == "app-test-001"
    calls = []

    class Router:
        async def choose_for(self, provider, app_id, question, choices):
            calls.append((provider, app_id, question, choices))
            return 1

    jobs = iter((job,))
    monkeypatch.setattr(worker, "claim_model_decision", lambda _sessions: next(jobs, None))

    async def run_router():
        task = asyncio.create_task(worker.classify_comments(scene.sessions, Router()))
        try:
            async with asyncio.timeout(4):
                while True:
                    with scene.sessions() as db:
                        if db.scalar(select(CommentEvent.reason_code)) == "model_observed":
                            return
                    await asyncio.sleep(0.02)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run_router())
    assert calls and calls[0][0:2] == ("bailian", "app-test-001")


def test_expired_model_sweep_is_bounded_and_keeps_fresh_jobs_available(real_source_client, monkeypatch):
    scene = model_scene(real_source_client, "assist")
    clock = utc_now()
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    monkeypatch.setattr(worker, "MODEL_SWEEP_BATCH_SIZE", 2, raising=False)
    subscription = scene.subscription
    worker.record_comment(scene.sessions, subscription,
                          candidate("still-fresh", clock, "轻行椅附袋子吗"), model_available=True)

    with scene.sessions.begin() as db:
        for event_id, decision, deadline in (
            ("earliest", "model_pending", clock - timedelta(seconds=1)),
            ("a-at-cutoff", "model_running", clock),
            ("b-at-cutoff", "model_pending", clock),
            ("already-closed", "handoff", clock - timedelta(seconds=2)),
        ):
            db.add(CommentEvent(id=event_id, session_id=subscription.session_id, source="douyinlive", text="测试旧问题",
                                received_at=clock - timedelta(seconds=10), model_generation=subscription.generation,
                                model_deadline=deadline, decision=decision, reason_code=decision))

    def outcomes():
        with scene.sessions() as db:
            return dict(db.execute(select(CommentEvent.id, CommentEvent.reason_code)).all())

    worker.expire_model_decisions(scene.sessions)
    first = outcomes()
    assert {item: first[item] for item in ("earliest", "a-at-cutoff", "b-at-cutoff", "already-closed")} == {
        "earliest": "model_timeout", "a-at-cutoff": "model_timeout",
        "b-at-cutoff": "model_pending", "already-closed": "handoff",
    }
    job = worker.claim_model_decision(scene.sessions)
    assert job and first[job.comment_id] == "model_pending"
    worker.finish_model_decision(scene.sessions, job, candidate_id=1)
    worker.expire_model_decisions(scene.sessions)
    assert outcomes() == {**first, "b-at-cutoff": "model_timeout", job.comment_id: "model_selected"}


@pytest.mark.parametrize("change", ["withdraw_only", "withdraw_secondary", "expires", "republished"])
def test_model_worker_rechecks_all_candidate_evidence_before_outbound(real_source_client, monkeypatch, change):
    client = real_source_client
    scene = model_scene(client, "assist", scene_mode="shadow")
    clock = utc_now()
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    monkeypatch.setattr(knowledge, "utc_now", lambda: clock)
    monkeypatch.setattr(provider_usage, "utc_now", lambda: clock)
    target_id = scene.fact_id
    target_etag = scene.fact_tag
    expires_at = clock + timedelta(milliseconds=500)
    if change == "withdraw_secondary":
        room_id = data(send(client, "GET", scene.path, scene.android))["room_id"]
        draft = send(client, "POST", "/knowledge", scene.android, {"room_id": room_id, "product": "轻行椅",
                     "topic": "尺寸", "keywords": ["占地"], "answer": "轻行椅包装盒约四十厘米宽。"})
        target_id = data(draft, 201)["id"]
        response = send(client, "POST", f"/knowledge/{target_id}/publish", scene.android, etag=draft.headers["ETag"])
        data(response)
        target_etag = response.headers["ETag"]
    elif change == "expires":
        draft = send(client, "PATCH", f"/knowledge/{target_id}", scene.android,
                     {"expires_at": expires_at.isoformat()}, etag=target_etag)
        data(draft)
        response = send(client, "POST", f"/knowledge/{target_id}/publish", scene.android, etag=draft.headers["ETag"])
        data(response)
        target_etag = response.headers["ETag"]

    worker.record_comment(scene.sessions, scene.subscription,
                          candidate("withdrawn-model-candidate", clock, "轻行椅附袋子吗"), model_available=True)
    job = worker.claim_model_decision(scene.sessions)
    assert job is not None
    expected = {scene.fact_id, target_id}
    assert {reply.evidence["id"] for reply in job.replies.values()} == expected
    candidate_to_keep = next(choice for choice, reply in job.replies.items() if reply.evidence["id"] == scene.fact_id)
    if change == "expires":
        clock = expires_at
    else:
        response = send(client, "POST", f"/knowledge/{target_id}/withdraw", scene.android, etag=target_etag)
        assert data(response)["published_revision"] is None
        if change == "republished":
            clock += timedelta(milliseconds=10)
            restored = data(send(client, "POST", f"/knowledge/{target_id}/publish", scene.android,
                                 etag=response.headers["ETag"]))
            earlier = job.replies[candidate_to_keep].evidence
            assert restored["published_revision"] == earlier["revision"] and restored["published_at"] != earlier["published_at"]

    claimed_jobs = iter((job,))
    monkeypatch.setattr(worker, "claim_model_decision", lambda _sessions: next(claimed_jobs, None))
    provider_calls = []

    def provider(request):
        body = json.loads(request.content)
        provider_calls.append(json.loads(body["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps({"candidate_id": candidate_to_keep}),
        }}]})

    async def run_worker():
        selector = DeepSeekSelector("test-only", http_transport=httpx.MockTransport(provider))
        task = asyncio.create_task(worker.classify_comments(scene.sessions, selector))
        try:
            async with asyncio.timeout(4):
                while True:
                    if task.done():
                        task.result()
                    with scene.sessions() as db:
                        event = db.get(CommentEvent, job.comment_id)
                        if event.decision not in {"model_pending", "model_running"}:
                            return event.reply_action, event.reason_code
                    await asyncio.sleep(0.02)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    outcome = asyncio.run(run_worker())
    assert not provider_calls
    assert outcome == ("handoff", "model_evidence_changed")
    assert data(send(client, "GET", "/provider-usage", scene.android))["deepseek"]["used"] == 0
    with scene.sessions() as db:
        assert db.scalar(select(PlaybackTask.id)) is None


@pytest.mark.parametrize("operation", ["claim", "finish_after_deadline"])
def test_sqlite_model_writers_wait_and_recheck_the_deadline(real_source_client, monkeypatch, operation):
    client = real_source_client
    scene = model_scene(client, "assist", scene_mode="shadow")
    clock = utc_now()
    monkeypatch.setattr(worker, "utc_now", lambda: clock)
    worker.record_comment(scene.sessions, scene.subscription,
                          candidate("model-writer-lock", clock, "轻行椅附袋子吗"), model_available=True)

    def pass_deadline():
        nonlocal clock
        clock += worker.MODEL_BUDGET

    if operation == "claim":
        job = with_competing_sqlite_writer(client, lambda: worker.claim_model_decision(scene.sessions))
        assert job is not None
        worker.finish_model_decision(scene.sessions, job, candidate_id=1)
        expected = "model_observed"
    else:
        job = worker.claim_model_decision(scene.sessions)
        assert job is not None
        with_competing_sqlite_writer(client, lambda: worker.finish_model_decision(scene.sessions, job, candidate_id=1),
                                     before_release=pass_deadline)
        expected = "model_timeout"
    with scene.sessions() as db:
        assert db.scalar(select(CommentEvent.reason_code)) == expected
        assert db.scalar(select(PlaybackTask.id)) is None


@pytest.mark.parametrize("allowed,text,outcome", [
    (False, "轻行椅附袋子吗", "model_forbidden"),
    (True, "轻行椅订单编号是多少", "model_sensitive_input"),
])
def test_rejects_unapproved_or_private_content_before_model_queue(real_source_client, allowed, text, outcome):
    client = real_source_client
    scene = model_scene(client, "assist", grants_model=allowed)
    worker.record_comment(scene.sessions, scene.subscription, candidate("rejected", utc_now(), text), model_available=True)
    assert worker.claim_model_decision(scene.sessions) is None
    assert data(send(client, "GET", scene.path + "/comments", scene.android))["items"][0]["reason_code"] == outcome


@pytest.mark.parametrize("outcome", ["model_evidence_changed", "model_timeout"])
def test_model_result_degrades_if_late_or_fact_withdrawn(real_source_client, outcome):
    client = real_source_client
    scene = model_scene(client, "assist")
    worker.record_comment(scene.sessions, scene.subscription, candidate("model", utc_now(), "轻行椅附袋子吗"), model_available=True)
    job = worker.claim_model_decision(scene.sessions)
    if outcome == "model_evidence_changed":
        data(send(client, "POST", f"/knowledge/{scene.fact_id}/withdraw", scene.android, etag=scene.fact_tag))
        worker.finish_model_decision(scene.sessions, job, candidate_id=1)
    else:
        worker.finish_model_decision(scene.sessions, replace(job, deadline=utc_now() - timedelta(milliseconds=1)), candidate_id=1)
    assert worker.claim_generation(scene.sessions) is None
    comment = data(send(client, "GET", scene.path + "/comments", scene.android))["items"][0]
    assert comment["action"] == "handoff" and comment["reason_code"] == outcome
    worker.record_comment(scene.sessions, scene.subscription, candidate("next-faq", utc_now()), model_available=True)
    assert worker.claim_generation(scene.sessions).text == "可以折叠后收纳。"
