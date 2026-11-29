import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .db import create_engine_for


MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def migration_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    return config


def current_revision(connection) -> bool:
    current = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
    expected = set(ScriptDirectory.from_config(migration_config()).get_heads())
    return bool(expected and current == expected)


def sqlite_columns(schema) -> dict[str, set[str]]:
    return {name: {column["name"] for column in schema.get_columns(name)}
            for name in schema.get_table_names() if name != "alembic_version"}


def legacy_dev_columns() -> dict[str, set[str]]:
    config = migration_config()
    reference = create_engine("sqlite+pysqlite://")
    try:
        with reference.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0002_runtime")
            return sqlite_columns(inspect(connection))
    finally:
        reference.dispose()


def upgrade_database(engine, *, adopt_dev_schema=False) -> None:
    config = migration_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        if adopt_dev_schema:
            schema = inspect(connection)
            tables = set(schema.get_table_names())
            if tables and "alembic_version" not in tables:
                # The first local release created its tables without migration metadata.
                if sqlite_columns(schema) != legacy_dev_columns():
                    raise RuntimeError("现有 SQLite 表结构与项目已知的旧版结构不匹配，无法自动迁移。")
                command.stamp(config, "0002_runtime")
        command.upgrade(config, "head")


def main() -> int:
    if not os.getenv("ZBZS_DATABASE_URL", "").strip():
        print("迁移需要显式配置 ZBZS_DATABASE_URL。", file=sys.stderr)
        return 2
    settings = Settings.from_env()
    try:
        engine = create_engine_for(settings)
        try:
            if engine.dialect.name not in {"sqlite", "postgresql"}:
                raise RuntimeError("不支持的数据库类型。")
            sqlite = engine.dialect.name == "sqlite"
            if sqlite:
                if not engine.url.database or engine.url.database == ":memory:":
                    raise RuntimeError("迁移需要可持久化的 SQLite 文件。")
                Path(engine.url.database).parent.mkdir(parents=True, exist_ok=True)
            upgrade_database(engine, adopt_dev_schema=sqlite and settings.dev_mode)
        finally:
            engine.dispose()
    except (SQLAlchemyError, OSError, ValueError, RuntimeError, ImportError, CommandError):
        print("数据库迁移失败，请核对连接、权限及迁移历史。", file=sys.stderr)
        return 1
    print("数据库迁移已完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
