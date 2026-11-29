import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import worker, worker_health
from app.config import Settings
from app.db import as_utc, utc_now
from app.main import create_app
from app.runtime_models import RuntimeWorker
from test_worker import real_source_client, with_competing_sqlite_writer


def test_worker_publishes_and_finalizes_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_health, "HEARTBEAT_INTERVAL", 0.02)
    settings = Settings(dev_mode=True, signing_key="development-worker-health-test-key-only",
                        database_url="sqlite+pysqlite:///" + (tmp_path / "health.sqlite3").as_posix())
    with TestClient(create_app(settings)) as client:
        sessions = client.app.state.session_factory

        async def run():
            heartbeat = asyncio.create_task(worker.run_worker(sessions, object(), SimpleNamespace(configured=True),
                                                              tmp_path / "media"))
            try:
                async with asyncio.timeout(2):
                    while True:
                        with sessions() as db:
                            row = db.scalar(select(RuntimeWorker))
                            if row and row.seen_at > row.started_at:
                                assert row.stopped_at is None and row.tts_configured and not row.model_configured
                                return row.id, as_utc(row.seen_at)
                        await asyncio.sleep(0.01)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

        worker_id, last_pulse = asyncio.run(run())
        with sessions() as db:
            row = db.get(RuntimeWorker, worker_id)
            assert row.stopped_at is not None and as_utc(row.stopped_at) >= last_pulse


@pytest.mark.parametrize("phase", ["refresh", "shutdown"])
def test_sqlite_worker_heartbeat_waits_for_a_competing_writer(real_source_client, monkeypatch, phase):
    client = real_source_client
    sessions = client.app.state.session_factory
    initial = clock = utc_now()
    sleeping = Event()
    advance_stage = Event()

    async def controlled_sleep(_interval):
        if sleeping.is_set():
            raise asyncio.CancelledError
        sleeping.set()
        assert advance_stage.wait(5)
        if phase == "shutdown":
            raise asyncio.CancelledError

    def advance_clock():
        nonlocal clock
        clock += timedelta(seconds=2)

    async def pulse():
        try:
            await worker_health.publish_heartbeats(sessions, identity="local-worker", tts_configured=True,
                                                    model_configured=False)
        except asyncio.CancelledError:
            pass

    monkeypatch.setattr(worker_health, "utc_now", lambda: clock)
    monkeypatch.setattr(worker_health, "asyncio", SimpleNamespace(sleep=controlled_sleep))
    with ThreadPoolExecutor(1) as executor:
        task = executor.submit(lambda: asyncio.run(pulse()))
        assert sleeping.wait(5)

        def stage():
            advance_stage.set()
            return task.result(timeout=5)

        with_competing_sqlite_writer(client, stage, before_release=advance_clock)

    with sessions() as db:
        row = db.get(RuntimeWorker, "local-worker")
        assert as_utc(row.seen_at) == (clock if phase == "refresh" else initial)
        assert row.stopped_at is not None and as_utc(row.stopped_at) == clock
