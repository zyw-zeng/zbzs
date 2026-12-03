import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Base, create_engine_for
from app.models import AuditEvent, Membership, User, VoiceProfile, Workspace
from app.provision import main


@pytest.fixture
def operator_database(tmp_path):
    settings = Settings(database_url=f"sqlite+pysqlite:///{(tmp_path / 'operator.db').as_posix()}")
    engine = create_engine_for(settings)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        admin = User(username="ops-admin", password_hash="not-used-by-this-test", role="platform_admin")
        merchant = User(username="tenant-shop", password_hash="not-used-by-this-test", role="merchant")
        workspace = Workspace(name="Workspace display name")
        db.add_all((admin, merchant, workspace))
        db.flush()
        db.add(Membership(workspace_id=workspace.id, user_id=merchant.id, role="owner"))
        ids = {"admin": admin.id, "merchant": merchant.id, "workspace": workspace.id}
        db.commit()
    yield settings, engine, ids
    engine.dispose()


def test_voice_updates_label_without_rebinding_existing_or_reenabling(operator_database, capsys):
    settings, engine, ids = operator_database
    args = ["voice", "--workspace", ids["workspace"], "--actor", "ops-admin",
            "--provider-voice-id", "Chinese (Mandarin)_test", "--label"]
    assert main(args + ["初始音色"], settings=settings) == 0
    with Session(engine) as db:
        voice = db.scalar(select(VoiceProfile))
        first_id = voice.id
        voice.enabled = False
        db.commit()
    assert main(args + ["修改音色"], settings=settings) == 0
    with Session(engine) as db:
        rows = list(db.scalars(select(VoiceProfile)))
        assert [(item.id, item.label, item.enabled) for item in rows] == [(first_id, "修改音色", False)]
        assert all(event.changes["record_id"] == first_id for event in db.scalars(select(AuditEvent)))
    assert "Chinese (Mandarin)_test" not in capsys.readouterr().out
