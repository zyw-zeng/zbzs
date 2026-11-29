import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app import preflight, start_readiness
from app.db import iso, utc_now
from app.models import Entitlement, RoomGrant
from app.runtime_models import LiveSession, RuntimeWorker
from test_audio_readiness import open_room
from test_operations import admin_token
from test_runtime import data, send
from test_worker import ROOM_KEY, real_source_client


def test_web_android_and_cli_agree_on_the_plan_crossing_beijing_midnight(real_source_client, monkeypatch, capsys):
    client = real_source_client
    state = client.app.state
    owner, web, android, room = open_room(client, admin_token(client), "plan-midnight")
    now = (utc_now() + timedelta(days=2)).replace(hour=15, minute=15, second=0, microsecond=0)
    cutoff = now + timedelta(minutes=45)
    monkeypatch.setenv("ZBZS_DATABASE_URL", state.settings.database_url)
    monkeypatch.setattr(preflight, "utc_now", lambda: now)
    monkeypatch.setattr(start_readiness, "utc_now", lambda: now)
    with state.session_factory.begin() as db:
        grant = db.scalar(select(RoomGrant).where(RoomGrant.workspace_id == owner["workspace_id"]))
        grant.valid_until = cutoff
        grant_id = grant.id
        db.get(Entitlement, owner["workspace_id"]).valid_until = now + timedelta(minutes=90)
        db.add(RuntimeWorker(id="plan-midnight-test", started_at=now, seen_at=now, tts_configured=True,
                             model_configured=False))
    before = data(send(client, "GET", "/settings", web))

    def read_all(minutes, mode="attended"):
        query = f"?mode={mode}&planned_minutes={minutes}"
        web_plan = data(send(client, "GET", f"/rooms/{room}/authorization-plan{query}", web))
        android_plan = data(send(client, "GET", f"/app/rooms/{room}/start-readiness{query}", android))
        status = preflight.main(["--workspace", owner["username"], "--room-key", ROOM_KEY, "--mode", mode,
                                 "--planned-minutes", str(minutes)])
        cli_plan = json.loads(capsys.readouterr().out)
        for snapshot in (web_plan, android_plan, cli_plan):
            assert snapshot["mode"] == mode and datetime.fromisoformat(snapshot["as_of"]) == now
            assert snapshot["plan"] == web_plan["plan"]
            assert snapshot["authorization_window"] == web_plan["authorization_window"]
        return web_plan, status

    for minutes, coverage, status in ((44, "covered", 0), (45, "expires_by_plan_end", 2), (46, "expires_by_plan_end", 2)):
        snapshot, exit_code = read_all(minutes)
        assert exit_code == status
        assert snapshot["plan"] == {
            "minutes": minutes, "starts_at": iso(now), "ends_at": iso(now + timedelta(minutes=minutes)),
            "coverage": coverage,
        }
        assert snapshot["authorization_window"]["limiting_factor"] == "room"
        assert datetime.fromisoformat(snapshot["plan"]["ends_at"]).astimezone(ZoneInfo("Asia/Shanghai")).hour == (
            23 if minutes == 44 else 0
        )

    with state.session_factory.begin() as db:
        db.get(RoomGrant, grant_id).allow_playback = False
        db.get(Entitlement, owner["workspace_id"]).valid_until = cutoff
    denied, exit_code = read_all(10)
    assert denied["plan"]["coverage"] == "unavailable" and denied["authorization_window"] is None and exit_code == 2
    shadow, exit_code = read_all(10, "shadow")
    assert shadow["plan"]["coverage"] == "covered" and shadow["authorization_window"]["limiting_factor"] == "both"
    assert exit_code == 0
    assert data(send(client, "GET", "/settings", web)) == before
    with state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(LiveSession)) == 0
