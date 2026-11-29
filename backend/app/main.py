from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from .accounts import bootstrap_admin, router as account_router
from .config import Settings
from .contracts import ApiError, register_contracts, success
from .db import Base, create_engine_for
from .merchant import router as merchant_router


PREFIX = "/api/v1/live"
MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def create_app(settings: Settings | None = None, runtime_router=None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = create_engine_for(settings)
    sessions = sessionmaker(engine, expire_on_commit=False)
    init_sqlite = settings.dev_mode and engine.dialect.name == "sqlite"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings.validate()
        if init_sqlite:
            Base.metadata.create_all(engine)
        if settings.bootstrap_admin_username:
            with sessions() as db:
                bootstrap_admin(db, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="直播助手 API", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = sessions
    register_contracts(app)

    @app.get("/healthz")
    def health(request: Request):
        return success(request, {"status": "ok"})

    @app.get("/readyz")
    def ready(request: Request):
        try:
            with engine.connect() as connection:
                if init_sqlite:
                    actual = set(inspect(connection).get_table_names())
                    if not set(Base.metadata.tables) <= actual:
                        raise ApiError(503, "schema_not_ready", "数据库结构尚未就绪")
                else:
                    current = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
                    cfg = Config()
                    cfg.set_main_option("script_location", str(MIGRATIONS))
                    expected = set(ScriptDirectory.from_config(cfg).get_heads())
                    if not expected or current != expected:
                        raise ApiError(503, "schema_not_ready", "数据库迁移尚未就绪")
        except SQLAlchemyError as exc:
            raise ApiError(503, "database_not_ready", "数据库尚未就绪") from exc
        return success(request, {"status": "ready"})

    app.include_router(account_router, prefix=PREFIX)
    app.include_router(merchant_router, prefix=PREFIX)
    if runtime_router is not None:
        app.include_router(runtime_router, prefix=PREFIX)
    else:
        try:
            runtime = import_module("app.runtime")
        except ModuleNotFoundError as exc:
            if exc.name != "app.runtime":
                raise
        else:
            runtime.configure_runtime(app)
    return app


app = create_app()
