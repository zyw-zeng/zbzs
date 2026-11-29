from sqlalchemy import select
from test_foundation import call, client, login, onboard  # noqa: F401 - shared HTTP fixture

from app.narration_models import NarrationVersion


def merchant_room(client, name):
    admin = login(client, "test_admin", "Test-only-pass-123")["access_token"]
    _, _, account = onboard(client, admin, name)
    web = login(client, name, account["initial_password"])["access_token"]
    android = login(client, name, account["initial_password"], "android")["access_token"]
    response = call(client, "POST", "/rooms", web, {"Idempotency-Key": "room"},
                    json={"room_key": "demo-room", "label": "讲解直播间"})
    assert response.status_code == 201
    return web, android, response.json()["data"]["id"]


def draft_body(room_id, **updates):
    return {"room_id": room_id, "label": " 折叠椅讲解 ",
            "lines": [" 折叠方便收纳。 ", "  可看直播间商品区。 ", "折叠方便收纳。"],
            "interval_seconds": 30, **updates}


def test_ordered_script_keeps_immutable_publications_and_withdrawal_state(client):
    web, android, room_id = merchant_room(client, "narration-owner")
    body = draft_body(room_id)
    headers = {"Idempotency-Key": "new-script"}
    created = call(client, "POST", "/narration", web, headers, json=body)
    assert created.status_code == 201, created.text
    draft = created.json()["data"]
    assert draft["label"] == "折叠椅讲解"
    assert draft["lines"] == ["折叠方便收纳。", "可看直播间商品区。", "折叠方便收纳。"]
    replay = call(client, "POST", "/narration", web, headers, json=body)
    assert replay.json()["data"] == draft and replay.headers["ETag"] == created.headers["ETag"]
    assert call(client, "POST", "/narration", android, {"Idempotency-Key": "duplicate"}, json=body).status_code == 409

    path = f"/narration/{draft['id']}"
    published = call(client, "POST", path + "/publish", android,
                     {"If-Match": created.headers["ETag"], "Idempotency-Key": "publish-v1"})
    assert published.status_code == 200, published.text
    first = published.json()["data"]
    assert (first["published_revision"], first["published_line_count"], first["published_interval_seconds"]) == (1, 3, 30)
    updated = call(client, "PATCH", path, web, {"If-Match": published.headers["ETag"]},
                   json={"label": "新版开场", "lines": ["现在看一下椅子。"], "interval_seconds": 0})
    assert updated.status_code == 200, updated.text
    view = call(client, "GET", f"/narration?room_id={room_id}&limit=1", android).json()["data"]["items"][0]
    assert view["draft_revision"] == 2 and view["interval_seconds"] == 0
    assert view["published_label"] == first["label"] and view["published_interval_seconds"] == 30
    stale = call(client, "POST", path + "/withdraw", android,
                 {"If-Match": published.headers["ETag"], "Idempotency-Key": "stale-delete"})
    assert stale.status_code == 412
    withdrawn = call(client, "POST", path + "/withdraw", android,
                     {"If-Match": updated.headers["ETag"], "Idempotency-Key": "withdraw"})
    assert withdrawn.status_code == 200 and withdrawn.headers["ETag"] != updated.headers["ETag"]
    unfixed = withdrawn.json()["data"]
    assert unfixed["label"] == "新版开场"
    assert all(unfixed[field] is None for field in (
        "published_revision", "published_label", "published_line_count", "published_interval_seconds", "published_at",
    ))
    with client.app.state.session_factory() as db:
        original = db.scalar(select(NarrationVersion).where(NarrationVersion.script_id == draft["id"]))
        assert (original.revision, original.lines, original.interval_seconds) == (1, draft["lines"], 30)


def test_narration_input_and_room_isolation(client):
    web, _, room_id = merchant_room(client, "narration-shop")
    other, _, _ = merchant_room(client, "narration-other")
    invalid = [
        {"lines": ["   "]}, {"lines": ["折叠\t椅"]}, {"lines": ["长" * 29]},
        {"lines": ["允许"] * 31}, {"interval_seconds": 3601}, {"interval_seconds": "20"},
    ]
    for sequence, updates in enumerate(invalid):
        response = call(client, "POST", "/narration", web, {"Idempotency-Key": f"invalid-{sequence}"},
                        json=draft_body(room_id, **updates))
        assert response.status_code == 422
    foreign = call(client, "POST", "/narration", other, {"Idempotency-Key": "foreign"}, json=draft_body(room_id))
    assert foreign.status_code == 404
    created = call(client, "POST", "/narration", web, {"Idempotency-Key": "real"}, json=draft_body(room_id))
    path = f"/narration/{created.json()['data']['id']}"
    assert call(client, "GET", path, other).status_code == 404
    assert call(client, "PATCH", path, web, json={"label": "没有版本"}).status_code == 428


def test_narration_window_is_shared_published_and_can_be_cleared(client):
    web, android, room_id = merchant_room(client, "narration-window")
    invalid_windows = (
        {"start": "23:00", "end": "23:00"}, {"start": "9:00", "end": "21:00"},
        {"start": "11:00", "end": "24:00"}, {"start": "12:00"},
        {"start": "08:00", "end": "19:00", "timezone": "GMT"},
    )
    for sequence, window in enumerate(invalid_windows):
        response = call(client, "POST", "/narration", web, {"Idempotency-Key": f"window-invalid-{sequence}"},
                        json=draft_body(room_id, playback_window=window))
        assert response.status_code == 422

    night = {"start": "22:30", "end": "06:15"}
    draft = call(client, "POST", "/narration", web, {"Idempotency-Key": "draft-window"},
                 json=draft_body(room_id, playback_window=night))
    assert draft.status_code == 201, draft.text
    assert draft.json()["data"]["playback_window"] == night
    path = f"/narration/{draft.json()['data']['id']}"
    publish = call(client, "POST", path + "/publish", android,
                   {"If-Match": draft.headers["ETag"], "Idempotency-Key": "night"})
    assert publish.status_code == 200, publish.text
    assert publish.json()["data"]["published_playback_window"] == night

    cleared = call(client, "PATCH", path, web, {"If-Match": publish.headers["ETag"]}, json={"playback_window": None})
    assert cleared.status_code == 200, cleared.text
    current = call(client, "GET", path, android).json()["data"]
    assert current["playback_window"] is None and current["published_playback_window"] == night
    stale = call(client, "PATCH", path, android, {"If-Match": publish.headers["ETag"]},
                 json={"playback_window": {"start": "08:00", "end": "20:00"}})
    assert stale.status_code == 412
    all_day = call(client, "POST", path + "/publish", android,
                   {"If-Match": cleared.headers["ETag"], "Idempotency-Key": "all-day"})
    assert all_day.status_code == 200, all_day.text
    assert all_day.json()["data"]["published_playback_window"] is None
    with client.app.state.session_factory() as db:
        snapshots = db.scalars(select(NarrationVersion).where(NarrationVersion.script_id == current["id"])
                              .order_by(NarrationVersion.revision)).all()
        assert [version.playback_window for version in snapshots] == [night, None]
