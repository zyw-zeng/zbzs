from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from app.config import Settings
from app.db import create_engine_for
from app.main import create_app
from app.schema import MIGRATIONS


def test_dev_startup_upgrades_existing_unversioned_runtime_database(tmp_path, monkeypatch):
    database_url = "sqlite+pysqlite:///" + (tmp_path / "original-runtime.sqlite3").as_posix()
    monkeypatch.setenv("ZBZS_DATABASE_URL", database_url)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    command.upgrade(config, "0002_runtime")
    settings = Settings(database_url=database_url, dev_mode=True, signing_key="local-legacy-sqlite-test-signing-key")
    engine = create_engine_for(settings)
    with engine.begin() as connection:
        # Older local startup used create_all, so the same tables had no Alembic version.
        connection.exec_driver_sql("DROP TABLE alembic_version")
        connection.exec_driver_sql(
            "INSERT INTO workspaces (id, name, created_at) VALUES ('original-workspace', '原有工作区', CURRENT_TIMESTAMP)"
        )

    with TestClient(create_app(settings)) as client:
        assert client.get("/readyz").status_code == 200
    with engine.connect() as connection:
        columns = {column["name"] for column in inspect(connection).get_columns("comment_events")}
        assert {"reply_action", "reason_code", "evidence", "reply_policy_version"} <= columns
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == ScriptDirectory.from_config(config).get_current_head()
        assert connection.exec_driver_sql("SELECT name FROM workspaces").scalar_one() == "原有工作区"
    engine.dispose()
