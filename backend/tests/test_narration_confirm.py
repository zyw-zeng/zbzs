from test_foundation import call, client, login, onboard  # noqa: F401 - shared HTTP fixture

from app.models import NarrationLine


def merchant_room(client, name):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, record = onboard(client, admin, name)
    web = login(client, name, record["initial_password"])["access_token"]
    room = call(client, "POST", "/rooms", web, {"Idempotency-Key": "room"},
                json={"room_key": "demo-room", "label": "产品间"})
    assert room.status_code == 201
    return web, room.json()["data"]["id"]


def test_narration_generate_confirm_append_regenerate(client):
    web, room_id = merchant_room(client, "narration-confirm")
    created = call(client, "POST", "/products", web, {"Idempotency-Key": "create"},
                   json={"room_id": room_id, "product": "折叠椅", "fact": "铝合金轻量可折叠。"})
    assert created.status_code == 201, created.text
    fact_id = created.json()["data"]["id"]

    gen = call(client, "POST", f"/products/{fact_id}/narration/generate", web,
               {"Idempotency-Key": "gen"}, json={"count": 3})
    assert gen.status_code == 200, gen.text
    items = gen.json()["data"]["items"]
    assert len(items) == 3 and all(i["status"] == "draft" for i in items)

    listed = call(client, "GET", f"/products/{fact_id}/narration", web).json()["data"]["items"]
    assert len(listed) == 3

    first_id = items[0]["id"]
    conf = call(client, "POST", f"/products/{fact_id}/narration/confirm", web,
                {"Idempotency-Key": "conf"}, json={"line_ids": [first_id]})
    assert conf.json()["data"]["confirmed"] == 1

    conf_all = call(client, "POST", f"/products/{fact_id}/narration/confirm", web,
                    {"Idempotency-Key": "conf-all"}, json={"confirm_all": True})
    assert conf_all.json()["data"]["confirmed"] == 2

    appended = call(client, "POST", f"/products/{fact_id}/narration/append", web,
                    {"Idempotency-Key": "app"}, json={"count": 2})
    assert appended.json()["data"]["added"] == 2

    regen = call(client, "POST", f"/narration-lines/{first_id}/regenerate", web,
                 {"Idempotency-Key": "regen"}, json={"feedback": "太短，加长一点"})
    assert regen.status_code == 200, regen.text
    assert regen.json()["data"]["status"] == "draft"

    # 状态与条数核对
    with client.app.state.session_factory() as db:
        lines = db.query(NarrationLine).filter(NarrationLine.fact_id == fact_id).all()
        statuses = [line.status for line in lines]
        assert len(lines) == 5
        assert statuses.count("confirmed") == 2
        assert statuses.count("draft") == 3
