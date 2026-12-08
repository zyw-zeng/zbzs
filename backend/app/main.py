import os
from contextlib import asynccontextmanager
from importlib import import_module
from uuid import UUID

from fastapi import FastAPI, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from .accounts import bootstrap_admin, router as account_router
from .admin_voice_profiles import router as admin_voice_profiles_router
from .admin_voices import router as admin_voices_router
from .admin_voices import assignment_router as admin_voices_assignment_router
from .admin_models import router as admin_models_router
from .admin_models import assignment_router as admin_models_assignment_router
from .admin_provider_config import router as admin_provider_config_router
from .audio_preparation import router as audio_preparation_router
from .audio_readiness import router as audio_readiness_router
from .config import Settings
from .contracts import ApiError, register_contracts, success
from .db import create_engine_for
from .knowledge import router as knowledge_router
from .merchant import router as merchant_router
from .narration import router as narration_router
from .provider_usage import router as provider_usage_router
from .tts_router import load_overrides
from .model_router import load_model_overrides
from .realtime import router as realtime_router
from .reply_preview import router as reply_preview_router
from .schema import current_revision, upgrade_database
from .voice_preview import router as voice_preview_router


PREFIX = "/api/v1/live"


def create_app(settings: Settings | None = None, runtime_router=None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = create_engine_for(settings)
    sessions = sessionmaker(engine, expire_on_commit=False)
    init_sqlite = settings.dev_mode and engine.dialect.name == "sqlite"
    try:
        launch_id = str(UUID(os.getenv("ZBZS_LAUNCH_API_ID", "")))
    except ValueError:
        launch_id = None

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings.validate()
        if init_sqlite:
            upgrade_database(engine, adopt_dev_schema=True)
        if settings.bootstrap_admin_username:
            with sessions() as db:
                bootstrap_admin(db, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        with sessions() as db:
            load_overrides(db)
            load_model_overrides(db)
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
                if not current_revision(connection):
                    raise ApiError(503, "schema_not_ready", "数据库迁移尚未就绪")
        except SQLAlchemyError as exc:
            raise ApiError(503, "database_not_ready", "数据库尚未就绪") from exc
        headers = {"X-ZBZS-Launch-ID": launch_id} if launch_id else None
        return success(request, {"status": "ready"}, headers=headers)

    # Match the room grant collection before the generic account action route.
    app.include_router(admin_voice_profiles_router, prefix=PREFIX)
    app.include_router(admin_voices_router, prefix=PREFIX)
    app.include_router(admin_voices_assignment_router, prefix=PREFIX)
    app.include_router(admin_models_router, prefix=PREFIX)
    app.include_router(admin_models_assignment_router, prefix=PREFIX)
    app.include_router(admin_provider_config_router, prefix=PREFIX)
    app.include_router(provider_usage_router, prefix=PREFIX)
    app.include_router(realtime_router, prefix=PREFIX)
    app.include_router(account_router, prefix=PREFIX)
    app.include_router(merchant_router, prefix=PREFIX)
    app.include_router(voice_preview_router, prefix=PREFIX)
    app.include_router(audio_readiness_router, prefix=PREFIX)
    app.include_router(audio_preparation_router, prefix=PREFIX)
    app.include_router(reply_preview_router, prefix=PREFIX)
    app.include_router(knowledge_router, prefix=PREFIX)
    app.include_router(narration_router, prefix=PREFIX)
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
