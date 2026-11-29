from datetime import timedelta

from sqlalchemy import select
from test_foundation import call, client, login, onboard  # noqa: F401 - shared HTTP fixture

from app.db import iso, utc_now
from app.knowledge_models import ProductFactVersion


def merchant_room(client, name):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, record = onboard(client, admin, name)
    web = login(client, name, record["initial_password"])["access_token"]
    android = login(client, name, record["initial_password"], "android")["access_token"]
    room = call(client, "POST", "/rooms", web, {"Idempotency-Key": "room"},
                json={"room_key": "demo-room", "label": "产品间"})
    assert room.status_code == 201
    return web, android, room.json()["data"]["id"]


def example(room_id, **overrides):
    return {"room_id": room_id, "product": " 双人折叠椅 ", "topic": " 材质 ",
            "keywords": [" 铝合金 ", "铝合金", "   ", " ａｌｕ ", "ALU"], "answer": "椅架采用铝合金。", **overrides}


def test_publish_update_and_withdraw_preserve_the_immutable_snapshot(client):
    web, android, room_id = merchant_room(client, "knowledge-shop")
    cutoffs = [iso(utc_now() + timedelta(days=offset)) for offset in (1, 2)]
    original = example(room_id, expires_at=cutoffs[0])
    created = call(client, "POST", "/knowledge", web, {"Idempotency-Key": "create-note"}, json=original)
    assert created.status_code == 201, created.text
    first = created.json()["data"]
    assert first["keywords"] == ["铝合金", "alu"] and first["published_expires_at"] is None
    replay = call(client, "POST", "/knowledge", web, {"Idempotency-Key": "create-note"}, json=original)
    assert replay.json()["data"]["id"] == first["id"] and replay.headers["ETag"] == created.headers["ETag"]

    path = f"/knowledge/{first['id']}"
    published = call(client, "POST", path + "/publish", android,
                     {"If-Match": created.headers["ETag"], "Idempotency-Key": "publish-note"})
    assert published.status_code == 200, published.text
    assert published.json()["data"]["published_expires_at"] == cutoffs[0]
    draft = call(client, "PATCH", path, web, {"If-Match": published.headers["ETag"]},
                 json={"answer": "不同批次材质接近。", "expires_at": cutoffs[1]})
    assert draft.status_code == 200, draft.text
    assert draft.json()["data"]["draft_revision"] == 2
    assert draft.json()["data"]["published_revision"] == 1
    listed = call(client, "GET", f"/knowledge?room_id={room_id}&limit=1", android).json()["data"]
    assert listed["items"][0]["published_expires_at"] == cutoffs[0]
    assert listed["items"][0]["expires_at"] == cutoffs[1]

    stale = call(client, "POST", path + "/withdraw", web,
                 {"If-Match": published.headers["ETag"], "Idempotency-Key": "stale-withdraw"})
    assert stale.status_code == 412
    withdrawn = call(client, "POST", path + "/withdraw", web,
                     {"If-Match": draft.headers["ETag"], "Idempotency-Key": "withdraw"})
    assert withdrawn.status_code == 200 and withdrawn.headers["ETag"] != draft.headers["ETag"]
    withdrawn_data = withdrawn.json()["data"]
    assert withdrawn_data["draft_revision"] == 2
    assert all(withdrawn_data[field] is None for field in ("published_revision", "published_at", "published_expires_at"))
    with client.app.state.session_factory() as db:
        version = db.scalar(select(ProductFactVersion).where(ProductFactVersion.fact_id == first["id"]))
        assert version.answer == original["answer"] and iso(version.expires_at) == cutoffs[0]


def test_validation_room_isolation_and_expired_publication(client):
    web, _, room_id = merchant_room(client, "knowledge-store")
    foreign, _, _ = merchant_room(client, "knowledge-other")
    for key, overrides in (
        ("empty", {"keywords": ["  "]}),
        ("length", {"answer": "长" * 57}),
        ("naive", {"expires_at": "2099-12-31T12:00:00"}),
    ):
        request = call(client, "POST", "/knowledge", web, {"Idempotency-Key": key}, json=example(room_id, **overrides))
        assert request.status_code == 422

    request = call(client, "POST", "/knowledge", foreign, {"Idempotency-Key": "foreign"}, json=example(room_id))
    assert request.status_code == 404
    expired = call(client, "POST", "/knowledge", web, {"Idempotency-Key": "old-fact"},
                   json=example(room_id, expires_at=iso(utc_now() - timedelta(days=1))))
    assert expired.status_code == 201
    path = f"/knowledge/{expired.json()['data']['id']}"
    assert call(client, "GET", path, foreign).status_code == 404
    assert call(client, "PATCH", path, web, json={"topic": "升级"}).status_code == 428
    result = call(client, "POST", path + "/publish", web,
                  {"If-Match": expired.headers["ETag"], "Idempotency-Key": "old-publish"})
    assert result.status_code == 422
    assert call(client, "GET", path, web).json()["data"]["published_revision"] is None
