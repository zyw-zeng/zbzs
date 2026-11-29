from types import SimpleNamespace

import pytest


def test_launcher_passes_incomplete_profile_to_read_only_preflight(monkeypatch):
    from app import launch

    monkeypatch.setattr(launch, "load_environment", lambda _: {"ZBZS_DOUYINLIVE_API_KEY": ""})
    called = []

    def run_module(module, args, environment):
        called.append((module, args, environment))
        return 2

    monkeypatch.setattr(launch, "run_module", run_module)
    arguments = ["--workspace", "trial-owner", "--room-key", "123", "--probe-source"]
    assert launch.main(["run", "preflight", *arguments]) == 2
    assert called == [("app.preflight", arguments, {"ZBZS_DOUYINLIVE_API_KEY": ""})]


def test_launch_check_uses_only_owned_api_ready_signal(monkeypatch):
    from app import launch

    class Http:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 8010)

        def request(self, method, path):
            assert (method, path) == ("GET", "/readyz")

        def getresponse(self):
            return SimpleNamespace(status=200, getheader=lambda _name: "another-api-instance")

        def close(self):
            pass

    monkeypatch.setattr(launch, "HTTPConnection", Http)
    assert not launch.api_is_ready("0.0.0.0", 8010, "expected-instance")


def test_launcher_stops_api_when_worker_never_reports_ready(monkeypatch, tmp_path):
    from app import launch

    created = []
    stopped = []

    class Child:
        def __init__(self, name):
            self.name = name
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            stopped.append(self.name)
            self.returncode = 0

        def wait(self, timeout):
            return self.returncode

    def spawn(module, _args, environment):
        created.append((module, environment.copy()))
        return Child(module)

    def wait_ready(child, check, *_args, **_options):
        if child.name == "app.worker":
            raise launch.LaunchFailure("worker_failed")

    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "wait_ready", wait_ready)
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(dispose=lambda: None))
    marked = []
    monkeypatch.setattr(launch, "mark_worker_stopped", lambda _, worker_id: marked.append(worker_id))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///test.db"},
                             sqlite_path=None, media_dir=tmp_path)
    args = SimpleNamespace(host="127.0.0.1", port=8010, startup_timeout=0.1, verify_only=True, migrate=False)
    with pytest.raises(launch.LaunchFailure, match="worker_failed"):
        launch.serve(config, args)
    assert [name for name, _ in created] == ["uvicorn", "app.worker"]
    assert created[0][1]["ZBZS_DATABASE_URL"] == created[1][1]["ZBZS_DATABASE_URL"]
    assert created[0][1]["ZBZS_LAUNCH_API_ID"] and created[1][1]["ZBZS_LAUNCH_WORKER_ID"]
    assert stopped == ["app.worker", "uvicorn"]
    assert marked == [created[1][1]["ZBZS_LAUNCH_WORKER_ID"]]
