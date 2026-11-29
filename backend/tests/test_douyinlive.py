import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.adapters import douyinlive
from app.adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomStatus, SourceUnavailable


NOW = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
ROOM = "406413286526"
PLATFORM_SESSION = "7450289678248489001"
MSG = "7450289678248489002"


def fixture_adapter(**kwargs):
    return DouyinLiveAdapter("http://adapter.test:1088", "ws://adapter.test:1088/ws", "fixture-key", **kwargs)


def comment(at=NOW, room=PLATFORM_SESSION):
    meta = {"msgId": MSG, "roomId": room}
    if at is not None:
        meta["createTime"] = str(int(at.timestamp() * 1_000))
    return json.dumps({"method": "WebcastChatMessage", "content": "测试：能折叠吗？", "common": meta})


def test_probe_uses_fixed_downstream_api_and_actual_platform_room_id():
    def handle(request):
        assert str(request.url) == f"http://adapter.test:1088/api/v1/rooms/{ROOM}"
        assert request.headers["authorization"] == "Bearer fixture-key"
        return httpx.Response(200, json={"ok": True, "data": {"live_id": ROOM, "status": "online",
                                                             "is_live": True, "room_id": PLATFORM_SESSION}})

    probe = asyncio.run(fixture_adapter(http_transport=httpx.MockTransport(handle)).probe(ROOM))
    assert probe.online is True
    assert probe.platform_session_id == PLATFORM_SESSION


def test_room_probe_deadline_covers_an_incomplete_response():
    class IncompleteBody(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b'{"ok":'
            await asyncio.Event().wait()

        async def aclose(self):
            self.closed = True

    async def read():
        body = IncompleteBody()
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=body))
        adapter = fixture_adapter(http_transport=transport, timeout_seconds=0.05)
        with pytest.raises(SourceUnavailable, match="room probe failed"):
            await asyncio.wait_for(adapter.probe(ROOM), timeout=1)
        assert body.closed

    asyncio.run(read())


def test_room_probe_stops_reading_an_oversized_success_body():
    class OversizedBody(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield b" " * douyinlive.MAX_FRAME_BYTES
            yield b" "
            raise AssertionError("oversized response should have been closed")

        async def aclose(self):
            self.closed = True

    body = OversizedBody()
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, stream=body))
    with pytest.raises(SourceUnavailable, match="room probe was rejected"):
        asyncio.run(fixture_adapter(http_transport=transport).probe(ROOM))
    assert body.closed


def test_parser_does_not_treat_received_time_as_a_trusted_source_time():
    no_schema = fixture_adapter()
    candidate = no_schema.parse_frame(comment(), ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                      freshness_since=NOW - timedelta(seconds=8), received_at=NOW)
    assert isinstance(candidate, CommentCandidate)
    assert candidate.source_message_id == MSG
    assert candidate.source_at is None and not candidate.fresh_for_playback

    verified = fixture_adapter(timestamp_unit="milliseconds")
    for raw in (comment(at=None), comment(NOW - timedelta(minutes=1))):
        candidate = verified.parse_frame(raw, ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                         freshness_since=NOW - timedelta(seconds=8), received_at=NOW)
        assert not candidate.fresh_for_playback
    candidate = verified.parse_frame(comment(), ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                     freshness_since=NOW - timedelta(seconds=8), received_at=NOW)
    assert candidate.source_at == NOW and candidate.fresh_for_playback
    assert verified.parse_frame(comment(room="736383000"), ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                freshness_since=NOW + timedelta(milliseconds=1), received_at=NOW) is None


def test_explicit_platform_mismatch_requires_fresh_time_and_message_id():
    adapter = fixture_adapter(timestamp_unit="milliseconds")
    other_platform = "736383000"
    since = NOW - timedelta(seconds=9)

    def parse(raw, since=since):
        return adapter.parse_frame(raw, ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                   freshness_since=since, received_at=NOW)

    mismatch = comment(NOW - timedelta(seconds=8), room=other_platform)
    assert parse(mismatch) == RoomStatus("ROOM_STATUS_UNKNOWN", "unknown", ROOM, NOW)
    assert parse(mismatch, since=NOW - timedelta(seconds=7)) is None
    assert parse(mismatch, since=None) is None
    assert parse(comment(NOW - timedelta(seconds=8, milliseconds=1), room=other_platform)) is None
    assert parse(comment(NOW + timedelta(milliseconds=1), room=other_platform)) is None
    assert parse(comment(at=None, room=other_platform)) is None
    missing_id = json.loads(mismatch)
    del missing_id["common"]["msgId"]
    assert parse(json.dumps(missing_id)) is None
    assert fixture_adapter().parse_frame(mismatch, ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                         freshness_since=since, received_at=NOW) is None


def test_websocket_comments_are_shadow_until_online_and_after_state_loss(monkeypatch):
    def status(value, room=ROOM):
        return json.dumps({"type": "system", "event": "live_status", "code": value, "room_id": room})

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def __aiter__(self):
            corrupt = json.loads(comment())
            corrupt["content"] = "损坏的评论\0正文"
            mismatch = comment(room="736383000")
            for frame in [comment(), mismatch, status("ROOM_ONLINE", room="other-web-room"), mismatch,
                          status("ROOM_ONLINE"), json.dumps(corrupt), comment(), "not json", mismatch,
                          status("ROOM_ONLINE"), comment()]:
                yield frame

    def connect(url, **kwargs):
        assert url == f"ws://adapter.test:1088/ws/{ROOM}"
        assert kwargs["additional_headers"]["Authorization"] == "Bearer fixture-key"
        assert kwargs["proxy"] is None
        return Connection()

    monkeypatch.setattr(douyinlive, "connect", connect)
    monkeypatch.setattr(douyinlive, "utc_now", lambda: NOW)

    async def read():
        adapter = fixture_adapter(timestamp_unit="milliseconds")
        return [event async for event in adapter.events(ROOM, confirmed_platform_session_id=PLATFORM_SESSION,
                                                        freshness_since=NOW)]

    seen = asyncio.run(read())
    assert [item.code for item in seen if isinstance(item, RoomStatus)] == [
        "ROOM_ONLINE", "ROOM_STATUS_UNKNOWN", "ROOM_ONLINE",
    ]
    assert [item.fresh_for_playback for item in seen if isinstance(item, CommentCandidate)] == [False, True, False]
