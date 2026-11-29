import asyncio
import json
import socket
from datetime import timedelta
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.adapters.douyinlive import CommentCandidate, DouyinLiveAdapter, RoomProbe, RoomStatus
from app.db import iso, utc_now
from app.models import Entitlement, RoomGrant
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


def test_preflight_stops_waiting_for_a_stalled_postgres_handshake(monkeypatch, capsys):
    from app import preflight

    connected, release_peer, peer_closed = Event(), Event(), Event()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4)
        port = listener.getsockname()[1]

        def hold_handshake():
            with listener.accept()[0]:
                connected.set()
                release_peer.wait(3)
            peer_closed.set()

        peer = Thread(target=hold_handshake, daemon=True)
        peer.start()
        monkeypatch.setenv("ZBZS_DATABASE_URL", f"postgresql://test_user:test_password@127.0.0.1:{port}/preflight")
        monkeypatch.setenv("ZBZS_DOUYINLIVE_HTTP_URL", "http://127.0.0.1:9")
        monkeypatch.setenv("ZBZS_DOUYINLIVE_WS_URL", "ws://127.0.0.1:9")
        monkeypatch.setenv("ZBZS_DOUYINLIVE_API_KEY", "test-source-key")
        monkeypatch.setattr(preflight, "DATABASE_CHECK_TIMEOUT_SECONDS", 0.9, raising=False)

        async def unexpected_probe(*_args, **_options):
            pytest.fail("An unconfirmed database cannot authorize a room probe")

        monkeypatch.setattr(DouyinLiveAdapter, "probe", unexpected_probe)
        try:
            assert preflight.main(["--workspace", "worker-merchant", "--room-key", ROOM_KEY, "--probe-source"]) == 2
            assert connected.is_set() and not peer_closed.is_set()
        finally:
            release_peer.set()
            peer.join(4)

    result = capsys.readouterr()
    outcome = json.loads(result.out)
    assert outcome["checks"]["database"] == "unavailable"
    assert outcome["checks"]["source_probe"] == "not_checked" and outcome["observation"] is None
    assert "test_password" not in result.out + result.err


def test_preflight_distinguishes_unmigrated_database_from_unavailable(monkeypatch, capsys, tmp_path):
    from app import preflight

    database = tmp_path / "unmigrated.sqlite3"
    database.touch()
    monkeypatch.setenv("ZBZS_DATABASE_URL", f"sqlite+pysqlite:///{database.as_posix()}")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_HTTP_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_WS_URL", "ws://127.0.0.1:9")
    monkeypatch.setenv("ZBZS_DOUYINLIVE_API_KEY", "unmigrated-fixture")
    monkeypatch.setenv("ZBZS_FIXTURE_SOURCE", "0")

    async def unexpected_probe(*_args, **_options):
        pytest.fail("An unmigrated database cannot authorize a room probe")

    monkeypatch.setattr(DouyinLiveAdapter, "probe", unexpected_probe)
    args = ["--workspace", "worker-merchant", "--room-key", ROOM_KEY, "--probe-source"]
    assert preflight.main(args) == 2
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["checks"]["database"] == "migration_needed"
    assert outcome["checks"]["source_probe"] == "not_checked"
    assert database.stat().st_size == 0

    database.write_bytes(b"invalid SQLite file" * 64)
    assert preflight.main(args) == 2
    assert json.loads(capsys.readouterr().out)["checks"]["database"] == "unavailable"


def test_preflight_reports_authorized_cutoff_and_checks_requested_duration(real_source_client, monkeypatch, capsys):
    from app import preflight

    client = real_source_client
    provision(client)
    monkeypatch.setenv("ZBZS_DATABASE_URL", client.app.state.settings.database_url)
    now = utc_now().replace(microsecond=0)
    monkeypatch.setattr(preflight, "utc_now", lambda: now)
    sessions = client.app.state.session_factory
    room_cutoff = now + timedelta(minutes=30)
    account_cutoff = now + timedelta(minutes=90)
    with sessions.begin() as db:
        workspace = preflight.read_workspace(db, "worker-merchant")
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace, RoomGrant.room_key == ROOM_KEY))
        db.get(Entitlement, workspace).valid_until = account_cutoff
        grant.valid_until = room_cutoff
        grant_id = grant.id
        db.add(RuntimeWorker(id="planned-trial-worker", started_at=now, seen_at=now, tts_configured=True,
                             model_configured=False))

    args = ["--workspace", "worker-merchant", "--room-key", ROOM_KEY, "--mode", "attended"]

    def check(minutes=None):
        run_args = args if minutes is None else [*args, "--planned-minutes", str(minutes)]
        status = preflight.main(run_args)
        return status, json.loads(capsys.readouterr().out)

    legacy_status, default = check()
    assert legacy_status == 0 and default["ready_for_field_check"] and "plan" not in default
    assert default["authorization_window"] == {
        "account_valid_until": account_cutoff.isoformat(), "room_valid_until": room_cutoff.isoformat(),
        "effective_valid_until": room_cutoff.isoformat(), "limiting_factor": "room",
    }
    status, covered = check(29)
    assert status == 0 and covered["plan"] == {
        "minutes": 29, "starts_at": iso(now), "ends_at": iso(now + timedelta(minutes=29)), "coverage": "covered",
    }
    status, expires = check(30)
    assert status == 2 and not expires["ready_for_field_check"]
    assert expires["checks"]["room_authorization"] == "valid" and expires["plan"]["coverage"] == "expires_by_plan_end"
    status, next_day = check(1441)
    assert status == 2 and next_day["plan"]["ends_at"] == iso(now + timedelta(minutes=1441))

    with sessions.begin() as db:
        db.get(Entitlement, workspace).valid_until = now + timedelta(minutes=12)
        db.get(RoomGrant, grant_id).valid_until = None
    status, shorter_account = check(13)
    assert status == 2 and shorter_account["authorization_window"]["limiting_factor"] == "account"
    assert shorter_account["authorization_window"]["room_valid_until"] is None

    with sessions.begin() as db:
        db.get(RoomGrant, grant_id).allow_playback = False
    status, denied = check(1)
    assert status == 2 and denied["checks"]["room_authorization"] == "playback_forbidden"
    assert denied["authorization_window"] is None and denied["plan"]["coverage"] == "unavailable"

    for invalid in (0, -1):
        with pytest.raises(SystemExit) as bad_duration:
            preflight.main([*args, "--planned-minutes", str(invalid)])
        assert bad_duration.value.code == 2
    assert preflight.main([*args, "--planned-minutes", "1000000000000000"]) == 2
    assert "超出可用日期范围" in capsys.readouterr().err


@pytest.mark.parametrize("delayed_read", [1, 2], ids=["initial", "after-observation"])
def test_preflight_uses_authorization_current_when_database_read_returns(real_source_client, monkeypatch, capsys, delayed_read):
    from app import preflight

    client = real_source_client
    provision(client)
    state = client.app.state
    monkeypatch.setenv("ZBZS_DATABASE_URL", state.settings.database_url)
    clock = utc_now()
    expires_at = clock + timedelta(seconds=1)
    monkeypatch.setattr(preflight, "utc_now", lambda: clock)
    with state.session_factory.begin() as db:
        workspace_id = preflight.read_workspace(db, "worker-merchant")
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace_id, RoomGrant.room_key == ROOM_KEY))
        grant.valid_until = expires_at
        db.add(RuntimeWorker(id="preflight-deadline-worker", started_at=clock, seen_at=clock,
                             tts_configured=True, model_configured=False))

    database_reads = 0
    read_database = preflight.read_database_checks

    def finish_read(*args):
        nonlocal clock, database_reads
        result = read_database(*args)
        database_reads += 1
        if database_reads == delayed_read:
            clock = expires_at
        return result

    calls = []

    async def probe(_adapter, room):
        calls.append("probe")
        return RoomProbe("online", "90000001", True)

    async def events(_adapter, room, **_options):
        calls.append("events")
        yield RoomStatus("ROOM_ONLINE", "online", room, clock)
        yield CommentCandidate("本机联调", "101", clock, clock, "90000001", True, ("seconds", "missing"))

    monkeypatch.setattr(preflight, "read_database_checks", finish_read)
    monkeypatch.setattr(DouyinLiveAdapter, "probe", probe)
    monkeypatch.setattr(DouyinLiveAdapter, "events", events)
    args = ["--workspace", "worker-merchant", "--room-key", ROOM_KEY, "--mode", "attended",
            "--observe-seconds", "1", "--diagnose-timestamps"]
    assert preflight.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert database_reads == delayed_read
    assert result["as_of"] == iso(expires_at) and result["checks"]["database"] == "ready"
    assert result["checks"]["room_authorization"] == "missing"
    assert result["authorization_window"] is None and result["observation"] is None
    assert result["timestamp_evidence"]["samples"] == 0 and not result["ready_for_field_check"]
    assert calls == ([] if delayed_read == 1 else ["probe", "events"])
    source_status = "not_checked" if delayed_read == 1 else "authorization_changed"
    assert result["checks"]["source_probe"] == result["checks"]["source_observation"] == source_status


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


@pytest.mark.parametrize(("change", "authorization"), [
    ("account_expired", "missing"),
    ("room_expired", "missing"),
    ("revoked", "missing"),
    ("playback_forbidden", "playback_forbidden"),
    ("renewed", "valid"),
    ("worker_stopped", "valid"),
])
def test_preflight_rechecks_current_scope_after_observation(real_source_client, monkeypatch, capsys, change, authorization):
    from app import preflight

    client = real_source_client
    provision(client)
    state = client.app.state
    monkeypatch.setenv("ZBZS_DATABASE_URL", state.settings.database_url)
    started_at = utc_now().replace(microsecond=0)
    finished_at = started_at + timedelta(seconds=2)
    new_cutoff = started_at + timedelta(minutes=20)
    clock = started_at
    monkeypatch.setattr(preflight, "utc_now", lambda: clock)
    with state.session_factory.begin() as db:
        workspace = preflight.read_workspace(db, "worker-merchant")
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == workspace, RoomGrant.room_key == ROOM_KEY))
        grant_id = grant.id
        if change == "account_expired":
            db.get(Entitlement, workspace).valid_until = finished_at
        if change == "room_expired":
            grant.valid_until = finished_at
        db.add(RuntimeWorker(id="preflight-observation-worker", started_at=started_at, seen_at=started_at,
                             tts_configured=True, model_configured=False))

    requests = []

    class Source:
        def __init__(self, *_args, **_options):
            pass

        async def probe(self, room):
            requests.append(("probe", room))
            return RoomProbe("online", "90000001", True)

        async def events(self, room, **_options):
            nonlocal clock
            requests.append(("events", room))
            yield RoomStatus("ROOM_ONLINE", "online", room, started_at)
            clock = finished_at
            with state.session_factory.begin() as db:
                grant = db.get(RoomGrant, grant_id)
                if change == "revoked":
                    grant.revoked_at = finished_at
                elif change == "playback_forbidden":
                    grant.allow_playback = False
                elif change == "renewed":
                    grant.revision += 1
                    grant.valid_until = new_cutoff
                elif change == "worker_stopped":
                    db.get(RuntimeWorker, "preflight-observation-worker").stopped_at = finished_at
            yield CommentCandidate("不会汇入操作报告的评论", "101", clock, clock, "90000001", True,
                                   ("seconds", "missing"))

    monkeypatch.setattr(preflight, "DouyinLiveAdapter", Source)
    args = ["--workspace", "worker-merchant", "--room-key", ROOM_KEY, "--mode", "attended",
            "--observe-seconds", "1", "--diagnose-timestamps"]
    if change == "renewed":
        args.extend(("--planned-minutes", "5"))
    assert preflight.main(args) == 2
    outcome = json.loads(capsys.readouterr().out)
    assert requests == [("probe", ROOM_KEY), ("events", ROOM_KEY)]
    assert outcome["as_of"] == iso(finished_at) and not outcome["ready_for_field_check"]
    assert outcome["checks"]["room_authorization"] == authorization
    if change == "worker_stopped":
        assert outcome["checks"]["worker"] == "offline" and outcome["checks"]["tts"] == "not_configured"
        assert outcome["checks"]["source_probe"] == "online" and outcome["checks"]["source_observation"] == "received"
        assert outcome["observation"]["fresh_comment"] and outcome["timestamp_evidence"]["samples"] == 1
    else:
        assert outcome["checks"]["source_probe"] == outcome["checks"]["source_observation"] == "authorization_changed"
        assert outcome["observation"] is None and outcome["timestamp_evidence"]["samples"] == 0
    if change == "renewed":
        assert outcome["authorization_window"]["effective_valid_until"] == new_cutoff.isoformat()
        assert outcome["plan"] == {"minutes": 5, "starts_at": iso(started_at),
                                   "ends_at": iso(started_at + timedelta(minutes=5)), "coverage": "covered"}
    elif authorization != "valid":
        assert outcome["authorization_window"] is None and outcome["checks"]["worker"] == "not_checked"


@pytest.mark.parametrize(("mode", "later_age", "expected_status", "expected_age", "fresh"), [
    ("attended", None, "unverified_comment", 9, False),
    ("attended", 1, "received", 1, True),
    ("attended", 8, "received", 8, True),
    ("shadow", None, "received", 9, False),
])
def test_source_observation_uses_the_worker_comment_age_limit(monkeypatch, mode, later_age, expected_status,
                                                             expected_age, fresh):
    from app import preflight

    started = utc_now().replace(microsecond=0)
    clock = started
    platform_id = "90000001"
    ages = (9,) if later_age is None else (9, later_age)

    class Source(DouyinLiveAdapter):
        async def probe(self, room):
            return RoomProbe("online", platform_id, True)

        async def events(self, room, **options):
            nonlocal clock
            yield RoomStatus("ROOM_ONLINE", "online", room, clock)
            for message_id, age in enumerate(ages, 1):
                clock = started + timedelta(seconds=8 + message_id)
                platform_time = clock - timedelta(seconds=age)
                frame = {"method": "WebcastChatMessage", "content": "本地联调评论", "common": {
                    "roomId": platform_id, "msgId": str(message_id), "createTime": int(platform_time.timestamp()),
                }}
                parsed = self.parse_frame(json.dumps(frame), room, received_at=clock, **options)
                assert parsed.fresh_for_playback
                yield parsed
            raise TimeoutError

    monkeypatch.setattr(preflight, "utc_now", lambda: clock)
    adapter = Source("http://127.0.0.1:9", "ws://127.0.0.1:9", "local-test-only", timestamp_unit="seconds")
    args = SimpleNamespace(room_key=ROOM_KEY, observe_seconds=10, mode=mode)
    checks = {"source_probe": "not_checked", "source_observation": "not_checked"}

    observation = asyncio.run(preflight.inspect_source(adapter, args, checks))

    assert checks == {"source_probe": "online", "source_observation": expected_status}
    assert observation == {"received_at": iso(clock), "source_at": iso(clock - timedelta(seconds=expected_age)),
                           "fresh_comment": fresh}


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
