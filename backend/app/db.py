from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime
from threading import Thread
from uuid import uuid4

from fastapi import Request
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session
from sqlalchemy.pool import StaticPool

from .config import Settings, database_url


SQLITE_WRITE = "zbzs_sqlite_write"


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def iso(value: datetime | None) -> str | None:
    return as_utc(value).isoformat().replace("+00:00", "Z") if value else None


def new_id() -> str:
    return str(uuid4())


def start_background_call(name, operation):
    result = Future()

    def run():
        try:
            result.set_result(operation())
        except Exception as error:
            result.set_exception(error)

    Thread(target=run, name=name, daemon=True).start()
    return result


def create_engine_for(settings: Settings) -> Engine:
    url = make_url(database_url(settings.database_url))
    if url.get_backend_name() != "sqlite":
        return create_engine(url, pool_pre_ping=True)
    options = {"poolclass": StaticPool} if url.database in {None, "", ":memory:"} else {}
    engine = create_engine(url, connect_args={"check_same_thread": False}, **options)

    @event.listens_for(engine, "connect")
    def enable_constraints(connection, _record):
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    @event.listens_for(engine, "begin")
    def begin_transaction(connection):
        mode = "BEGIN IMMEDIATE" if connection.get_execution_options().get(SQLITE_WRITE) else "BEGIN"
        connection.exec_driver_sql(mode)

    return engine


def reserve_sqlite_writer(session: Session) -> None:
    if session.get_bind().dialect.name == "sqlite":
        session.connection(execution_options={SQLITE_WRITE: True})


def get_db(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            reserve_sqlite_writer(session)
        yield session


def get_read_snapshot(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        yield session
