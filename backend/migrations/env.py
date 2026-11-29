from alembic import context
from sqlalchemy import create_engine, pool

from app.config import Settings, database_url
from app.db import Base
from app import models  # noqa: F401 - register foundation tables
from app import knowledge_models  # noqa: F401 - register product facts
from app import narration_models  # noqa: F401 - register narration scripts
from app import faq_audio  # noqa: F401 - register the private FAQ audio cache
from app import narration_audio  # noqa: F401 - register private narration audio
from app import voice_preview  # noqa: F401 - register private voice auditions
from app import listener_check_models  # noqa: F401 - register independent listener checks
from app import ops_alert_state  # noqa: F401 - register operator notification episodes
from app import provider_usage  # noqa: F401 - register workspace provider limits and usage

try:
    from app import runtime_models  # noqa: F401 - register runtime tables for comparison
except ImportError as exc:
    if exc.name not in {"app", "app.runtime_models"}:
        raise


url = database_url(Settings.from_env().database_url)


def run_online(connection):
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    external_connection = context.config.attributes.get("connection")
    if external_connection is not None:
        run_online(external_connection)
    else:
        engine = create_engine(url, poolclass=pool.NullPool)
        with engine.connect() as connection:
            run_online(connection)
