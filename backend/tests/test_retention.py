import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Base, create_engine_for
from app.models import AuthSession, Installation, Room, User, Workspace
from app.narration_runtime import NARRATION_ORIGIN
from app.retention import main
from app.runtime_models import CommentEvent, LiveSession, PlaybackReceipt, PlaybackTask


NOW = datetime(2026, 2, 5, 8, tzinfo=UTC)
OLD = NOW - timedelta(days=3)


@pytest.fixture
def scope(tmp_path, monkeypatch):
    url = "sqlite+pysqlite:///" + (tmp_path / "retention.db").as_posix()
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setenv("ZBZS_DATABASE_URL", url)
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(media))
    monkeypatch.setattr("app.retention.utc_now", lambda: NOW)
    engine = create_engine_for(Settings(database_url=url))
    Base.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        workspace = Workspace(name="retention workspace")
        user = User(username="retention-test", password_hash="unused", role="merchant")
        db.add_all((workspace, user))
        db.flush()
        room = Room(workspace_id=workspace.id, room_key="retention-room", label="Room")
        device = Installation(workspace_id=workspace.id, user_id=user.id, installation_id="test-device", label="Device")
        auth = AuthSession(user_id=user.id, workspace_id=workspace.id, audience="live_android",
                           credential_version=1, refresh_digest="a" * 64, expires_at=NOW + timedelta(days=1))
        db.add_all((room, device, auth))
        db.flush()
        live = LiveSession(id=str(uuid4()), workspace_id=workspace.id, user_id=user.id,
                           room_id=room.id, device_id=device.id, controller_session_id=auth.id,
                           room_label=room.label, platform_room_key=room.room_key, source="fixture",
                           mode="attended", status="active", generation=1, created_at=OLD, started_at=OLD)
        db.add(live)
        ids = {"session": live.id, "device": device.id}
    yield engine, media, ids
    engine.dispose()


def comment(db, session_id, text, *, source="fixture", at=OLD, decision="queued"):
    row = CommentEvent(id=str(uuid4()), session_id=session_id, text=text, source=source, received_at=at,
                       decision=decision, reply_action="speak", reason_code="faq_match",
                       evidence={"type": "faq", "id": "record", "revision": 3}, reply_policy_version=2)
    db.add(row)
    return row.id


def task(db, session_id, event_id, *, status="completed", expires=OLD):
    row = PlaybackTask(id=str(uuid4()), session_id=session_id, generation=1, comment_id=event_id,
                       kind="reply", status=status, expires_at=expires, created_at=OLD,
                       answer="approved response", faq_revision=3, config_revision=2,
                       audio_sha256="b" * 64, audio_size=3, duration_ms=20)
    db.add(row)
    return row.id


def write_file(root, name, at=OLD):
    path = root / name
    path.write_bytes(b"wav")
    os.utime(path, (at.timestamp(), at.timestamp()))
    return path


def test_retention_dry_run_then_apply_keeps_unrelated_and_live_data(scope, capsys):
    engine, media, ids = scope
    with Session(engine) as db, db.begin():
        terminal_comment = comment(db, ids["session"], "old raw private comment")
        active_comment = comment(db, ids["session"], "live comment")
        unknown_comment = comment(db, ids["session"], "unknown task state")
        new_comment = comment(db, ids["session"], "new comment", at=NOW)
        pending = comment(db, ids["session"], "pending model", decision="model_pending")
        running = comment(db, ids["session"], "running model", decision="model_running")
        internal = comment(db, ids["session"], "internal narration row", source=NARRATION_ORIGIN)
        old_unanswered = comment(db, ids["session"], "old unanswered", decision="fallback")
        old_at_boundary = comment(db, ids["session"], "boundary", at=NOW - timedelta(days=1))
        db.flush()
        terminal = task(db, ids["session"], terminal_comment)
        active = task(db, ids["session"], active_comment, status="generating")
        unknown = task(db, ids["session"], unknown_comment, status="future_status")
        not_expired = task(db, ids["session"], new_comment, expires=NOW + timedelta(hours=1))
        db.flush()
        db.add(PlaybackReceipt(event_id="retention-receipt", task_id=terminal, device_id=ids["device"],
                               ack_seq=3, status="completed", received_at=OLD))

    old_wav = write_file(media, f"{terminal}.wav")
    owned_tmp = write_file(media, f"{terminal}.{uuid4()}.tmp")
    keep = [
        write_file(media, f"{terminal}.{uuid4()}.tmp", NOW + timedelta(days=1)),
        write_file(media, f"{active}.wav"),
        write_file(media, f"{active}.{uuid4()}.tmp"),
        write_file(media, f"{unknown}.wav"),
        write_file(media, f"{not_expired}.wav"),
        write_file(media, f"{uuid4()}.wav"),
        write_file(media, f"{uuid4()}.{uuid4()}.tmp"),
        write_file(media, f"{terminal}.bak"),
        write_file(media, "old_notes.wav"),
    ]
    nested = media / "separate"
    nested.mkdir()
    keep.append(write_file(nested, f"{terminal}.wav"))
    args = ["--media-hours", "24", "--comment-days", "1"]

    assert main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"mode": "dry_run", "media_wav": 1, "media_tmp": 1, "comment_texts": 2, "errors": 0}
    assert old_wav.exists() and owned_tmp.exists()
    with Session(engine) as db:
        assert db.get(CommentEvent, terminal_comment).text

    assert main(args + ["--apply"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary == {"mode": "apply", "media_wav": 1, "media_tmp": 1, "comment_texts": 2, "errors": 0}
    assert not old_wav.exists() and not owned_tmp.exists()
    assert all(item.exists() for item in keep)
    with Session(engine) as db:
        original = db.get(CommentEvent, terminal_comment)
        assert original.text == ""
        assert original.evidence == {"type": "faq", "id": "record", "revision": 3}
        assert (original.decision, original.reply_action, original.reason_code, original.reply_policy_version) == (
            "queued", "speak", "faq_match", 2,
        )
        assert db.get(CommentEvent, old_unanswered).text == ""
        assert all(db.get(CommentEvent, item).text for item in
                   (new_comment, active_comment, unknown_comment, pending, running, internal, old_at_boundary))
        assert db.get(PlaybackTask, terminal).answer == "approved response"
        assert db.get(PlaybackReceipt, "retention-receipt").status == "completed"
        assert len(db.scalars(select(PlaybackTask)).all()) == 4

    assert main(args + ["--apply"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "mode": "apply", "media_wav": 0, "media_tmp": 0, "comment_texts": 0, "errors": 0,
    }


def test_orphan_temp_opt_in_and_links_do_not_touch_target(scope, tmp_path, capsys):
    _, media, _ = scope
    stale = write_file(media, f"{uuid4()}.{uuid4()}.tmp")
    fresh = write_file(media, f"{uuid4()}.{uuid4()}.tmp", NOW)
    malformed = write_file(media, f"{uuid4()}.old-worker.tmp")
    target = write_file(tmp_path, "outside-asset")
    hard_link = media / f"{uuid4()}.{uuid4()}.tmp"
    os.link(target, hard_link)
    assert main(["--media-hours", "24", "--orphan-tmp", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["media_tmp"] == 1
    assert not stale.exists()
    assert all(item.exists() for item in (fresh, malformed, hard_link, target))


def test_media_scope_and_candidate_never_follow_links(scope, tmp_path, monkeypatch, capsys):
    _, media, _ = scope
    target = write_file(tmp_path, "outside-asset")
    link = media / f"{uuid4()}.{uuid4()}.tmp"
    alias = tmp_path / "media-link"
    try:
        alias.symlink_to(media, target_is_directory=True)
        link.symlink_to(target)
        assert_link = os.path.islink
    except OSError:
        if os.name != "nt":
            pytest.skip("Creating symlinks is unavailable on this host")
        outside = tmp_path / "outside-folder"
        outside.mkdir()
        move_check = write_file(outside, target.name)
        for junction, folder in ((alias, media), (link, outside)):
            if junction.is_symlink():
                junction.unlink()
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(folder)],
                                    check=False, capture_output=True)
            if result.returncode != 0:
                pytest.skip("Creating Windows junctions is unavailable on this host")
        assert_link = os.path.isjunction
        target = move_check
    assert main(["--media-hours", "24", "--orphan-tmp", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["media_tmp"] == 0
    monkeypatch.setenv("ZBZS_MEDIA_DIR", str(alias))
    assert main(["--media-hours", "24", "--orphan-tmp", "--apply"]) == 2
    assert str(alias) not in capsys.readouterr().err
    assert assert_link(link) and assert_link(alias) and target.exists()


def test_rejects_implicit_database_or_file_scope_and_redacts_bad_config(scope, tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit) as result:
        main(["--media-hours", "0", "--apply"])
    assert result.value.code == 2
    with pytest.raises(SystemExit) as result:
        main(["--apply"])
    assert result.value.code == 2
    monkeypatch.delenv("ZBZS_MEDIA_DIR")
    assert main(["--media-hours", "24"]) == 2
    assert main(["--comment-days", "1"]) == 0
    monkeypatch.delenv("ZBZS_DATABASE_URL")
    assert main(["--comment-days", "1"]) == 2
    monkeypatch.setenv("ZBZS_DATABASE_URL", "not-a-valid-connection/private-secret")
    assert main(["--comment-days", "1"]) == 2
    missing = tmp_path / "not-created.db"
    monkeypatch.setenv("ZBZS_DATABASE_URL", "sqlite+pysqlite:///" + missing.as_posix())
    assert main(["--comment-days", "1"]) == 2 and not missing.exists()
    assert "private-secret" not in capsys.readouterr().err
