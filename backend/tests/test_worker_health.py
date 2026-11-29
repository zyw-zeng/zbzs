import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.db import as_utc
from app.main import create_app


def test_worker_publishes_and_finalizes_heartbeat(tmp_path, monkeypatch):
    from app import worker, worker_health
    from app.runtime_models import RuntimeWorker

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
