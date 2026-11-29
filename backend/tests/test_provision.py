from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Base, as_utc, create_engine_for
from app.models import AuditEvent, Membership, RoomGrant, User, VoiceProfile, Workspace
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


def grant_args(days=20, workspace="tenant-shop", reference="APPROVAL-100"):
    return ["room-grant", "--workspace", workspace, "--actor", "ops-admin", "--room-key", "123456789",
            "--authorization-ref", reference, "--valid-until", str(date.today() + timedelta(days=days))]


def revoke_args(room_key="123456789", reference="APPROVAL-STOP"):
    return ["room-revoke", "--workspace", "tenant-shop", "--actor", "ops-admin", "--room-key", room_key,
            "--authorization-ref", reference]


def test_grant_keeps_identity_and_audits_explicit_authorization(operator_database, capsys):
    settings, engine, ids = operator_database
    assert main(grant_args(), settings=settings) == 0
    with Session(engine) as db:
        grant = db.scalar(select(RoomGrant))
        assert grant.workspace_id == ids["workspace"] and grant.allow_playback is False and grant.allow_model is False
        assert grant.revision == 1
        first_id = grant.id
        first_cutoff = as_utc(grant.valid_until)
        event = db.scalar(select(AuditEvent))
        assert event.actor_id == ids["admin"] and event.target_id == ids["merchant"]
        assert event.changes["authorization_ref"] == "APPROVAL-100"
        assert event.changes["record_id"] == first_id
        assert event.changes["after"]["revision"] == 1

    assert main(grant_args(30, ids["workspace"], "APPROVAL-101") + ["--allow-playback", "--allow-model"], settings=settings) == 0
    assert main(grant_args(35, reference="APPROVAL-102"), settings=settings) == 0
    with Session(engine) as db:
        rows = list(db.scalars(select(RoomGrant)))
        assert len(rows) == 1 and rows[0].id == first_id
        assert rows[0].allow_playback is True and rows[0].allow_model is True and as_utc(rows[0].valid_until) > first_cutoff
        assert rows[0].revision == 3
        assert {event.changes["authorization_ref"] for event in db.scalars(select(AuditEvent))} == {
            "APPROVAL-100", "APPROVAL-101", "APPROVAL-102",
        }
    assert main(grant_args(35, reference="APPROVAL-103") + ["--deny-model"], settings=settings) == 0
    with Session(engine) as db:
        grant = db.scalar(select(RoomGrant))
        assert grant.allow_playback is True and grant.allow_model is False
        assert grant.revision == 4
    emitted = capsys.readouterr()
    assert first_id in emitted.out
    assert not any(value in emitted.out + emitted.err for value in ("APPROVAL-", "ops-admin", "tenant-shop", "123456789"))


def test_revoked_grant_requires_explicit_restoration_and_actor_must_be_admin(operator_database):
    settings, engine, ids = operator_database
    args = grant_args()
    assert main(["tenant-shop" if value == "ops-admin" else value for value in args], settings=settings) == 2
    with Session(engine) as db:
        assert db.scalar(select(RoomGrant)) is None
        assert db.scalar(select(AuditEvent)) is None
    assert main(revoke_args(), settings=settings) == 2
    assert main(args + ["--allow-playback", "--allow-model"], settings=settings) == 0
    assert main(["tenant-shop" if value == "ops-admin" else value for value in revoke_args()], settings=settings) == 2
    assert main(revoke_args(reference="https://example.invalid/private"), settings=settings) == 2
    assert main(revoke_args(), settings=settings) == 0
    with Session(engine) as db:
        grant = db.scalar(select(RoomGrant))
        revoked_at = grant.revoked_at
        assert revoked_at is not None
        assert grant.revision == 2
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "operator_revoke_room"))
        assert event.actor_id == ids["admin"] and event.target_id == ids["merchant"]
        assert event.changes["record_id"] == grant.id and event.changes["authorization_ref"] == "APPROVAL-STOP"
        assert event.changes["room_key"] == grant.room_key
    assert main(revoke_args(), settings=settings) == 0
    with Session(engine) as db:
        grant = db.scalar(select(RoomGrant))
        assert grant.revoked_at == revoked_at and grant.revision == 2
        assert len(list(db.scalars(select(AuditEvent).where(AuditEvent.action == "operator_revoke_room")))) == 1
    assert main(grant_args(reference="APPROVAL-NEW"), settings=settings) == 2
    for used_reference in ("APPROVAL-100", "APPROVAL-STOP"):
        assert main(grant_args(reference=used_reference) + ["--restore-revoked"], settings=settings) == 2
    with Session(engine) as db:
        assert db.scalar(select(RoomGrant)).revoked_at is not None
    assert main(grant_args(reference="APPROVAL-NEW") + ["--restore-revoked"], settings=settings) == 0
    with Session(engine) as db:
        grant = db.scalar(select(RoomGrant))
        assert grant.revoked_at is None and not grant.allow_playback and not grant.allow_model
        assert grant.revision == 3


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
