import json
from datetime import timedelta

import pytest

from app.adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomProbe, RoomStatus
from app.db import utc_now
from app.runtime_models import RuntimeWorker
from test_worker import ROOM_KEY, provision, real_source_client


def test_preflight_reports_missing_environment_without_network(monkeypatch, capsys):
    from app import preflight

    for name in ("ZBZS_DATABASE_URL", "ZBZS_DOUYINLIVE_HTTP_URL", "ZBZS_DOUYINLIVE_WS_URL", "ZBZS_DOUYINLIVE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert preflight.main(["--workspace", "missing", "--room-key", ROOM_KEY, "--probe-source"]) == 2
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["checks"]["database"] == "missing"
    assert outcome["checks"]["source_probe"] == "not_checked"


def test_preflight_will_observe_only_authorized_room(real_source_client, monkeypatch, capsys):
    from app import preflight

    client = real_source_client
    provision(client)
    monkeypatch.setenv("ZBZS_DATABASE_URL", client.app.state.settings.database_url)
    calls = []

    class Source:
        def __init__(self, *_args, **_options):
            pass

        async def probe(self, room):
            calls.append(room)
            return RoomProbe("online", "90000001", True)

        async def events(self, room, **_options):
            yield RoomStatus("ROOM_ONLINE", "online", room, utc_now())
            yield CommentCandidate("内容不应出现在预检输出", "101", utc_now(), utc_now(), "90000001", True)

    monkeypatch.setattr(preflight, "DouyinLiveAdapter", Source)
    args = ["--workspace", "worker-merchant", "--observe-seconds", "1"]
    assert preflight.main([*args, "--room-key", "9999"]) == 2
    assert calls == []
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["checks"]["room_authorization"] == "missing"
    now = utc_now()
    with client.app.state.session_factory.begin() as db:
        db.add(RuntimeWorker(id="local-mock-worker", started_at=now, seen_at=now, tts_configured=True,
                             model_configured=False))
    assert preflight.main([*args, "--room-key", ROOM_KEY, "--mode", "attended"]) == 0
    output = capsys.readouterr().out
    checked = json.loads(output)
    assert calls == [ROOM_KEY] and checked["ready_for_field_check"]
    assert "timestamp_evidence" not in checked
    assert checked["observation"]["fresh_comment"] is True
    assert checked["observation"]["received_at"]
    assert "内容不应出现在预检输出" not in output and "test-only-source-key" not in output


def test_preflight_timestamp_diagnosis_samples_authorized_confirmed_comments_without_configured_unit(
    real_source_client, monkeypatch, capsys,
):
    from app import preflight

    client = real_source_client
    provision(client)
    monkeypatch.setenv("ZBZS_DATABASE_URL", client.app.state.settings.database_url)
    monkeypatch.delenv("ZBZS_DOUYINLIVE_TIMESTAMP_UNIT")
    now = utc_now()
    with client.app.state.session_factory.begin() as db:
        db.add(RuntimeWorker(id="timestamp-diagnostic-worker", started_at=now, seen_at=now,
                             tts_configured=True, model_configured=False))

    platform_id = "90000001"
    duplicate = "1000000000000000137"
    timestamp_seconds = int(now.timestamp())
    timestamp_ms = int(now.timestamp() * 1000)
    calls = []

    def message(common, **fields):
        return {"method": "WebcastChatMessage", "content": "private-diagnostic-comment", "common": common, **fields}

    online = {"type": "system", "event": "live_status", "code": "ROOM_ONLINE", "room_id": ROOM_KEY}
    valid = message({"roomId": platform_id, "msgId": duplicate, "createTime": timestamp_seconds}, eventTime=timestamp_ms)
    implicit = message({"msgId": "105", "createTime": timestamp_seconds})
    frames = (
        valid,  # A comment before confirmation is not evidence.
        online,
        valid,
        message({"roomId": platform_id, "msgId": duplicate,
                 "createTime": int((now - timedelta(minutes=15)).timestamp())}),
        message({"roomId": platform_id}, eventTime="private-malformed-value"),
        message({"roomId": "90000002", "msgId": "104", "createTime": timestamp_seconds}),
        implicit,
    )

    class Source(DouyinLiveAdapter):
        async def probe(self, room):
            calls.append(room)
            return RoomProbe("online", platform_id, True)

        async def events(self, room, **options):
            for frame in frames:
                candidate = self.parse_frame(json.dumps(frame), room, received_at=now, **options)
                if candidate is not None:
                    yield candidate
            raise TimeoutError  # The observation window ends with the source still online.

    monkeypatch.setattr(preflight, "DouyinLiveAdapter", Source)
    args = ["--workspace", "worker-merchant", "--diagnose-timestamps"]
    with pytest.raises(SystemExit) as missing_window:
        preflight.main([*args, "--room-key", ROOM_KEY])
    assert missing_window.value.code == 2
    capsys.readouterr()
    args += ["--observe-seconds", "1"]
    assert preflight.main([*args, "--room-key", "9999"]) == 2
    assert calls == [] and json.loads(capsys.readouterr().out)["timestamp_evidence"]["samples"] == 0

    assert preflight.main([*args, "--room-key", ROOM_KEY]) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert calls == [ROOM_KEY] and result["ready_for_field_check"]
    assert result["checks"]["timestamp"] == "missing"
    assert result["checks"]["source_observation"] == "received"
    assert result["observation"]["source_at"] is None and not result["observation"]["fresh_comment"]
    evidence = result["timestamp_evidence"]
    assert evidence["samples"] == 3 and evidence["proximity_seconds"] == 60
    assert evidence["source_message_id"] == {"present": 2, "distinct": 1, "duplicates": 1}
    assert evidence["fields"]["common.createTime"] == {
        "seconds": 1, "milliseconds": 0, "missing": 1, "invalid": 0, "outside_window": 1, "ambiguous": 0,
    }
    assert evidence["fields"]["eventTime"] == {
        "seconds": 0, "milliseconds": 1, "missing": 1, "invalid": 1, "outside_window": 0, "ambiguous": 0,
    }
    assert not any(value in output for value in (duplicate, platform_id, "private-", "test-only-source-key"))

    assert preflight.main([*args, "--room-key", ROOM_KEY, "--mode", "attended"]) == 2
    attended = json.loads(capsys.readouterr().out)
    assert not attended["ready_for_field_check"] and attended["checks"]["timestamp"] == "missing"
    assert attended["observation"]["source_at"] is None and not attended["observation"]["fresh_comment"]
    assert attended["timestamp_evidence"] == evidence

    frames = (online, implicit)
    plain = [arg for arg in args if arg != "--diagnose-timestamps"]
    assert preflight.main([*plain, "--room-key", ROOM_KEY]) == 0
    plain_result = json.loads(capsys.readouterr().out)
    assert plain_result["checks"]["source_observation"] == "received" and plain_result["observation"]
    missing_code = preflight.main([*args, "--room-key", ROOM_KEY])
    missing = json.loads(capsys.readouterr().out)

    stopped_results = []
    for code in ("ROOM_OFFLINE", "ROOM_ENDED"):
        frames = (online, valid, {**online, "code": code})
        exit_code = preflight.main([*args, "--room-key", ROOM_KEY])
        stopped_results.append((exit_code, json.loads(capsys.readouterr().out)))

    outcomes = [(missing_code, missing["checks"]["source_observation"])]
    outcomes.extend((exit_code, report["checks"]["source_observation"]) for exit_code, report in stopped_results)
    assert outcomes == [(2, "unverified_comment"), (2, "offline"), (2, "ended")]
    assert not missing["ready_for_field_check"] and missing["observation"] is None
    assert missing["timestamp_evidence"]["samples"] == 0
    for _, stopped in stopped_results:
        assert not stopped["ready_for_field_check"] and stopped["observation"] == result["observation"]
        assert stopped["timestamp_evidence"]["samples"] == 1
