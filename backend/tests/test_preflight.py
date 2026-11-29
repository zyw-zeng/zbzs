import json

from app.adapters.douyinlive import CommentCandidate, RoomProbe, RoomStatus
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
    assert checked["observation"]["fresh_comment"] is True
    assert checked["observation"]["received_at"]
    assert "内容不应出现在预检输出" not in output and "test-only-source-key" not in output
