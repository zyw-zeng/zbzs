from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from app.launch_config import LaunchConfigError, load_environment, validate_environment


DEMO = {
    "ZBZS_DATABASE_URL": "sqlite+pysqlite:///./data/zbzs.sqlite3",
    "ZBZS_DEV_MODE": "1",
    "ZBZS_FIXTURE_SOURCE": "yes",
    "ZBZS_SIGNING_KEY": "local-only-signing-secret-for-config-tests",
}
SOURCE = {
    "ZBZS_DATABASE_URL": "postgresql://local-user:db-test-secret@localhost/zbzs",
    "ZBZS_SIGNING_KEY": DEMO["ZBZS_SIGNING_KEY"],
    "ZBZS_DOUYINLIVE_HTTP_URL": "http://127.0.0.1:1088",
    "ZBZS_DOUYINLIVE_WS_URL": "ws://127.0.0.1:1088/ws",
    "ZBZS_DOUYINLIVE_API_KEY": "literal-key-123456",
}


def test_load_environment_preserves_literals_and_explicit_blanks(tmp_path):
    profile = tmp_path / ".env"
    profile.write_text(
        '\ufeff# local profile\nZBZS_SIGNING_KEY="literal:${TOKEN} $TOKEN # stay"\n'
        "ZBZS_DOUYINLIVE_API_KEY= # clear inherited key\nZBZS_MEDIA_DIR='./media folder'\n",
        encoding="utf-8",
    )
    inherited = {"PATH": "example", "TOKEN": "never expand", "ZBZS_DOUYINLIVE_API_KEY": "old"}
    loaded = load_environment(profile, inherited=inherited)
    assert loaded == {**inherited, "ZBZS_SIGNING_KEY": "literal:${TOKEN} $TOKEN # stay",
                      "ZBZS_DOUYINLIVE_API_KEY": "", "ZBZS_MEDIA_DIR": "./media folder"}
    assert inherited["ZBZS_DOUYINLIVE_API_KEY"] == "old"
    assert load_environment(None, inherited={}) == {}


@pytest.mark.parametrize(("file_state", "hint"), [
    ("missing", "不存在"),
    ("directory", "路径及读取权限"),
    ("invalid_encoding", "UTF-8"),
])
def test_launch_identifies_an_unreadable_profile_without_leaking_path(tmp_path, capsys, file_state, hint):
    from app import launch

    profile = tmp_path / "private-pilot-path"
    if file_state == "directory":
        profile.mkdir()
    elif file_state == "invalid_encoding":
        profile.write_bytes(b"\xff\xfe#")
    assert launch.main(["--env-file", str(profile), "check"]) == 2
    output = capsys.readouterr()
    assert not output.out and hint in output.err
    assert "private-pilot-path" not in output.err


@pytest.mark.parametrize("raw", [
    "PATH=secret-which-must-not-be-mentioned\n",
    "ZBZS_X=one\nZBZS_X=secret-which-must-not-be-mentioned\n",
    'ZBZS_X="secret-which-must-not-be-mentioned\n',
    "ZBZS_X\n",
])
def test_load_environment_rejects_nonprofile_duplicate_and_malformed_lines(tmp_path, raw):
    profile = tmp_path / ".env"
    profile.write_text(raw, encoding="utf-8")
    with pytest.raises(LaunchConfigError, match="行") as raised:
        load_environment(profile, inherited={})
    assert "secret-which-must-not-be-mentioned" not in str(raised.value)


def test_demo_config_normalizes_paths_without_creating_any_artifacts(tmp_path):
    backend_dir = tmp_path / "backend"
    result = validate_environment({**DEMO, "ZBZS_MEDIA_DIR": "runtime/media"}, backend_dir=backend_dir)
    assert (result.mode, result.dev_mode, result.database_kind) == ("demo", True, "sqlite")
    assert result.sqlite_path == backend_dir / "data" / "zbzs.sqlite3"
    assert result.media_dir == backend_dir / "runtime" / "media"
    assert Path(make_url(result.environment["ZBZS_DATABASE_URL"]).database) == result.sqlite_path
    assert Path(result.environment["ZBZS_MEDIA_DIR"]) == result.media_dir
    assert DEMO["ZBZS_SIGNING_KEY"] not in repr(result)
    assert not backend_dir.exists()


def test_source_config_is_valid_for_observation_without_timestamp_unit(tmp_path):
    result = validate_environment(SOURCE, backend_dir=tmp_path)
    assert (result.mode, result.dev_mode, result.database_kind, result.sqlite_path) == ("source", False, "postgresql", None)
    assert result.environment["ZBZS_DATABASE_URL"] == SOURCE["ZBZS_DATABASE_URL"]
    assert result.media_dir == tmp_path / "data" / "media"
    assert "db-test-secret" not in repr(result)


def test_source_startup_allows_absent_partial_and_legitimate_minimax_config(tmp_path):
    key = "ZBZS_MINIMAX_ENDPOINT"
    custom = "https://voice.example.test:8443/custom/speech?GroupId=fixture-tenant"
    for overrides in ({key: ""}, {key: custom}, {"ZBZS_MINIMAX_API_KEY": "fixture-key", "ZBZS_MINIMAX_MODEL": ""}):
        result = validate_environment({**SOURCE, **overrides}, backend_dir=tmp_path)
        assert result.mode == "source"
        assert all(result.environment[name] == value for name, value in overrides.items())


@pytest.mark.parametrize("endpoint", [
    "http://voice.example.test/private-secret",
    "https://operator:private-secret@voice.example.test/speech",
    "https://bad..example.test/private-secret",
    "https://voice.example.test:65536/private-secret",
    "https://voice.example.test/speech#private-secret",
])
def test_launch_rejects_malformed_minimax_endpoint_without_exposing_it(tmp_path, endpoint):
    key = "ZBZS_MINIMAX_ENDPOINT"
    with pytest.raises(LaunchConfigError, match=key) as raised:
        validate_environment({**SOURCE, key: endpoint}, backend_dir=tmp_path)
    assert "private-secret" not in str(raised.value) and endpoint not in str(raised.value)


@pytest.mark.parametrize(("raw", "expected"), [(None, "1"), ("", "1"), ("  ", "1"), ("1", "1"), (" 8 ", "8")])
def test_reply_synthesis_concurrency_is_normalized_for_the_worker(tmp_path, raw, expected):
    key = "ZBZS_REPLY_SYNTHESIS_CONCURRENCY"
    environment = SOURCE if raw is None else {**SOURCE, key: raw}
    result = validate_environment(environment, backend_dir=tmp_path)
    assert result.environment[key] == expected


@pytest.mark.parametrize("raw", ["0", "9", "-2", "1.5", "１", "secret-which-must-not-be-mentioned"])
def test_reply_synthesis_concurrency_requires_an_integer_in_range(tmp_path, raw):
    key = "ZBZS_REPLY_SYNTHESIS_CONCURRENCY"
    with pytest.raises(LaunchConfigError, match=key) as raised:
        validate_environment({**SOURCE, key: raw}, backend_dir=tmp_path)
    assert "secret-which-must-not-be-mentioned" not in str(raised.value)


@pytest.mark.parametrize(("base", "overrides", "part"), [
    (DEMO, {"ZBZS_DATABASE_URL": ""}, "ZBZS_DATABASE_URL"),
    (DEMO, {"ZBZS_DATABASE_URL": "sqlite:///:memory:"}, "ZBZS_DATABASE_URL"),
    (DEMO, {"ZBZS_DATABASE_URL": "no-valid-route:db-test-secret"}, "ZBZS_DATABASE_URL"),
    (DEMO, {"ZBZS_SIGNING_KEY": "short"}, "ZBZS_SIGNING_KEY"),
    (DEMO, {"ZBZS_BOOTSTRAP_ADMIN_USERNAME": "platform-admin"}, "ZBZS_BOOTSTRAP_ADMIN"),
    (DEMO, {"ZBZS_DEV_MODE": "false"}, "ZBZS_DEV_MODE"),
    (DEMO, {"ZBZS_DEV_MODE": "maybe"}, "ZBZS_DEV_MODE"),
    (SOURCE, {"ZBZS_DOUYINLIVE_WS_URL": ""}, "ZBZS_DOUYINLIVE_WS_URL"),
    (SOURCE, {"ZBZS_DOUYINLIVE_HTTP_URL": "https://user:db-test-secret@host"}, "ZBZS_DOUYINLIVE_HTTP_URL"),
    (SOURCE, {"ZBZS_DOUYINLIVE_WS_URL": "https://example.invalid"}, "ZBZS_DOUYINLIVE_WS_URL"),
    (SOURCE, {"ZBZS_DOUYINLIVE_TIMESTAMP_UNIT": "nanoseconds"}, "ZBZS_DOUYINLIVE_TIMESTAMP_UNIT"),
    (SOURCE, {"ZBZS_DOUYINLIVE_TIMESTAMP_FIELD": "arbitrary"}, "ZBZS_DOUYINLIVE_TIMESTAMP_FIELD"),
    (SOURCE, {"ZBZS_DOUYINLIVE_API_KEY": "db-test-secret\nother"}, "ZBZS_DOUYINLIVE_API_KEY"),
])
def test_rejects_unsafe_or_ambiguous_startup_configuration_without_revealing_values(tmp_path, base, overrides, part):
    with pytest.raises(LaunchConfigError, match=part) as raised:
        validate_environment({**base, **overrides}, backend_dir=tmp_path)
    assert "db-test-secret" not in str(raised.value)


@pytest.mark.parametrize("failure_mode", ["write", "replace"])
def test_serve_refuses_unusable_private_media_before_starting_children(monkeypatch, tmp_path, failure_mode):
    from app import launch

    media = tmp_path / "media"
    media.mkdir()
    existing = media / "original.wav"
    existing.write_bytes(b"existing file")
    original_open = Path.open
    original_replace = Path.replace

    def open_file(path, mode="r", *args, **kwargs):
        if path.parent == media and mode == "xb":
            raise PermissionError("private diagnostic from storage")
        return original_open(path, mode, *args, **kwargs)

    def replace_file(path, target):
        if path.parent == media:
            assert Path(target).parent == media
            raise OSError("private diagnostic from storage")
        return original_replace(path, target)

    if failure_mode == "write":
        monkeypatch.setattr(Path, "open", open_file)
    else:
        monkeypatch.setattr(Path, "replace", replace_file)
    monkeypatch.setattr(launch, "spawn", lambda *_args: pytest.fail("API started before validating private media"))
    configuration = validate_environment({**DEMO, "ZBZS_MEDIA_DIR": str(media)}, backend_dir=tmp_path)
    with pytest.raises(launch.LaunchFailure, match="ZBZS_MEDIA_DIR") as rejected:
        launch.serve(configuration, launch.options(["serve", "--verify-only"]))
    assert "private diagnostic" not in str(rejected.value)
    assert list(media.iterdir()) == [existing] and existing.read_bytes() == b"existing file"


def test_media_storage_probes_real_task_filename_lengths_and_removes_only_its_files(monkeypatch, tmp_path):
    from app import launch

    media = tmp_path / "media"
    media.mkdir()
    existing = media / "original.wav"
    existing.write_bytes(b"existing file")
    actual_replace = Path.replace
    names = []

    def record_replacement(path, target):
        if path.parent == media:
            names.append((len(path.name), path.suffix, len(target.name), target.suffix))
            assert target.parent == media and target.is_file()
        return actual_replace(path, target)

    monkeypatch.setattr(Path, "replace", record_replacement)
    launch.verify_media_storage(media)
    assert names == [(77, ".tmp", 40, ".wav")]
    assert list(media.iterdir()) == [existing] and existing.read_bytes() == b"existing file"
