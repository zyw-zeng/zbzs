import json
import socket
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import timedelta
from threading import Event, Thread
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def completed_heartbeat_check(identity, state):
    future = Future()
    future.set_result((identity, state))
    return future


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


@pytest.mark.parametrize(("condition", "expected", "tag"), [
    ("ok", "ready", "v2.3.2"),
    ("unreachable", "unreachable", None),
    ("credentials", "credentials_rejected", None),
    ("redirect", "unexpected_response", None),
    ("malformed", "unexpected_response", None),
    ("oversized", "unexpected_response", None),
    ("wrong_build", "unsupported_build", None),
    ("open_ws", "auth_not_enforced", "v2.3.2"),
    ("open_http", "auth_not_enforced", "v2.3.2"),
    ("wrong_path", "unsupported_capabilities", "v2.3.2"),
    ("missing_chat", "unsupported_capabilities", "v2.3.2"),
    ("ws_unreachable", "websocket_unreachable", "v2.3.2"),
    ("ws_route_missing", "websocket_route_unavailable", "v2.3.2"),
    ("ws_redirect", "websocket_route_unavailable", "v2.3.2"),
    ("ws_anonymous", "auth_not_enforced", "v2.3.2"),
    ("ws_key_rejected", "websocket_credentials_rejected", "v2.3.2"),
])
def test_launch_can_check_pinned_source_service_without_looking_up_a_room(monkeypatch, capsys, condition, expected, tag):
    from app import launch
    from app.adapters.douyinlive import DouyinLiveAdapter, MAX_FRAME_BYTES

    http_url = "http://source-helper.test:12080/downstream"
    ws_url = "https://socket-helper.test:12443/proxy/ws/"
    api_key = "test-only-private-bearer"
    profile = {
        "ZBZS_DATABASE_URL": "postgresql://fixture:private-db-value@127.0.0.1/fixture",
        "ZBZS_SIGNING_KEY": "local-only-signing-key-for-launch-tests",
        "ZBZS_DOUYINLIVE_HTTP_URL": http_url + "/",
        "ZBZS_DOUYINLIVE_WS_URL": "wss://socket-helper.test:12443/proxy/ws",
        "ZBZS_DOUYINLIVE_API_KEY": api_key,
    }
    calls = []

    def reply(request):
        assert request.method == "GET"
        auth = request.headers.get("authorization")
        if str(request.url) == ws_url:
            calls.append(("websocket", bool(auth)))
            assert request.headers["upgrade"].lower() == "websocket"
            assert request.headers["connection"].lower() == "upgrade"
            assert request.headers["sec-websocket-version"] == "13" and request.headers["sec-websocket-key"]
            if condition == "ws_unreachable":
                raise httpx.ConnectError("private-transport-detail", request=request)
            if condition == "ws_route_missing":
                return httpx.Response(404)
            if condition == "ws_redirect":
                return httpx.Response(302, headers={"Location": "https://unauthorized-host.test/redirect"})
            if auth is None:
                return httpx.Response(400 if condition == "ws_anonymous" else 401)
            assert auth == "Bearer " + api_key
            return httpx.Response(401 if condition == "ws_key_rejected" else 400)
        assert str(request.url).startswith(http_url + "/api/v1/")
        endpoint = request.url.path.rsplit("/", 1)[-1]
        calls.append((endpoint, bool(auth)))
        if auth is None:
            assert endpoint == "health"
            return httpx.Response(200 if condition == "open_http" else 401)
        assert auth == "Bearer " + api_key
        if endpoint == "health":
            if condition == "unreachable":
                raise httpx.ConnectError("private-transport-detail", request=request)
            if condition == "credentials":
                return httpx.Response(401, text="private-response-body")
            if condition == "redirect":
                return httpx.Response(302, headers={"Location": "http://unauthorized-host.test/redirect"})
            if condition == "malformed":
                return httpx.Response(200, text="private-response-body")
            if condition == "oversized":
                return httpx.Response(200, content=b" " * (MAX_FRAME_BYTES + 1))
            value = {"status": "ok", "tag": "private-unsupported-build" if condition == "wrong_build" else "v2.3.2"}
        else:
            assert endpoint == "capabilities"
            value = {
                "api_version": "v1", "read_only": True, "message_transport": "websocket", "http_send_supported": False,
                "websocket_path": "/other" if condition == "wrong_path" else "/ws",
                "message_types": ["WebcastGiftMessage" if condition == "missing_chat" else "WebcastChatMessage"],
                "websocket_auth": {"required": condition != "open_ws", "scheme": "bearer", "header": "Authorization"},
            }
        return httpx.Response(200, json={"ok": True, "data": value, "request_id": "private-request-id"})

    def adapter(*args, **kwargs):
        return DouyinLiveAdapter(*args, **kwargs, http_transport=httpx.MockTransport(reply))

    monkeypatch.setattr(launch, "load_environment", lambda _: profile)
    monkeypatch.setattr(launch, "DouyinLiveAdapter", adapter, raising=False)
    assert launch.main(["check"]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "valid", "mode": "source", "database": "postgresql"}
    assert calls == []

    success = expected == "ready"
    assert launch.main(["check", "--probe-source"]) == (0 if success else 2)
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"status": "valid" if success else "invalid", "mode": "source",
                                       "database": "postgresql", "source_probe": {"status": expected, "tag": tag}}
    assert not any(secret in captured.out + captured.err for secret in ("private-", "source-helper.test", "socket-helper.test"))
    if condition in {"ok", "ws_key_rejected"}:
        assert calls == [("health", True), ("capabilities", True), ("health", False), ("websocket", False), ("websocket", True)]
    elif condition.startswith("ws_"):
        assert calls == [("health", True), ("capabilities", True), ("health", False), ("websocket", False)]
    elif condition == "open_http":
        assert calls == [("health", True), ("capabilities", True), ("health", False)]
    elif tag:
        assert calls == [("health", True), ("capabilities", True)]
    else:
        assert calls == [("health", True)]


def test_launch_probe_without_a_configured_source_does_not_make_requests(monkeypatch, capsys):
    from app import launch

    profile = {"ZBZS_DATABASE_URL": "sqlite:///fixture.sqlite", "ZBZS_DEV_MODE": "1",
               "ZBZS_FIXTURE_SOURCE": "1", "ZBZS_SIGNING_KEY": "local-only-signing-key-for-launch-tests"}
    monkeypatch.setattr(launch, "load_environment", lambda _: profile)

    def no_adapter(*_args, **_kwargs):
        raise AssertionError("No configured sidecar")

    monkeypatch.setattr(launch, "DouyinLiveAdapter", no_adapter, raising=False)
    assert launch.main(["check", "--probe-source"]) == 2
    assert json.loads(capsys.readouterr().out) == {"status": "invalid", "mode": "demo", "database": "sqlite",
                                                "source_probe": {"status": "not_configured", "tag": None}}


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


def test_launcher_reaps_its_child_when_readiness_headers_never_finish(monkeypatch, tmp_path):
    from app import launch

    started_response = Event()
    release_peer = Event()

    class Child:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout):
            assert self.returncode is not None

    child = Child()
    monkeypatch.setattr(launch, "spawn", lambda *_args: child)
    config = SimpleNamespace(mode="demo", environment={}, sqlite_path=None, media_dir=tmp_path)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4)

        def send_partial_response():
            with listener.accept()[0] as peer:
                peer.recv(1024)
                try:
                    peer.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                    started_response.set()
                    while not release_peer.wait(0.10):
                        peer.sendall(b"1")
                except OSError:
                    pass

        responder = Thread(target=send_partial_response, daemon=True)
        responder.start()
        args = launch.options(["serve", "--verify-only", "--startup-timeout", "1",
                               "--port", str(listener.getsockname()[1])])
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(launch.serve, config, args)
            try:
                assert started_response.wait(4)
                assert pending in wait([pending], timeout=2)[0], "partial HTTP headers still block the startup deadline"
                with pytest.raises(launch.LaunchFailure, match="API"):
                    pending.result()
                assert child.poll() == 0 and responder.is_alive()
            finally:
                release_peer.set()
                responder.join(3)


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


@pytest.mark.parametrize("stalled_operation", ["startup_read", "stop_record"])
def test_launcher_returns_and_reaps_children_when_database_io_stalls(monkeypatch, tmp_path, stalled_operation):
    from app import launch

    entered = Event()
    release = Event()
    children = []
    issued_ids = []

    class Child:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout):
            assert self.returncode is not None

    def spawn(module, _args, environment):
        child = Child()
        children.append((module, child))
        if module == "app.worker":
            issued_ids.append(environment["ZBZS_LAUNCH_WORKER_ID"])
        return child

    def database_read(_engine, identity):
        assert identity == issued_ids[0]
        if stalled_operation == "startup_read":
            entered.set()
            assert release.wait(5)
        return "online"

    class DatabaseSession:
        def __init__(self, _engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def begin(self):
            return self

        def execute(self, _statement):
            if stalled_operation == "stop_record":
                assert all(child.poll() is not None for _, child in children)
                entered.set()
                assert release.wait(5)

    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "api_is_ready", lambda *_args: True)
    monkeypatch.setattr(launch, "worker_heartbeat_state", database_read)
    monkeypatch.setattr(launch, "Session", DatabaseSession)
    monkeypatch.setattr(launch, "WORKER_STOP_RECORD_SECONDS", 0.15, raising=False)
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(
        dispose=lambda: None, dialect=SimpleNamespace(name="sqlite"),
    ))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///fixture.db"},
                             sqlite_path=None, media_dir=tmp_path)
    args = launch.options(["serve", "--verify-only", "--startup-timeout", "1"])
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(launch.serve, config, args)
        try:
            assert entered.wait(3)
            assert pending in wait([pending], timeout=2)[0], "database I/O is still blocking the supervisor"
            if stalled_operation == "startup_read":
                with pytest.raises(launch.LaunchFailure, match="worker"):
                    pending.result()
            else:
                assert pending.result() == 0
            assert [module for module, _ in children] == ["uvicorn", "app.worker"]
            assert all(child.poll() is not None for _, child in children)
        finally:
            release.set()


def test_running_launcher_recovers_only_worker_and_backs_off_until_it_is_healthy(monkeypatch, tmp_path, capsys):
    from app import launch

    now = 0.0
    api = None
    attempts = []
    kids = []
    marked = []
    ready_workers = 0

    class Child:
        def __init__(self, exit_at=None):
            self.exit_at = exit_at
            self.terminated = False

        def poll(self):
            if self.terminated:
                return 0
            if self.exit_at is not None and now >= self.exit_at:
                return 47
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, _timeout=None, **_kwargs):
            assert self.poll() is not None
            return self.poll()

    def spawn(module, _args, environment):
        nonlocal api
        if module == "uvicorn":
            assert api is None
            assert environment["ZBZS_LAUNCH_API_ID"]
            api = Child()
            return api
        assert api is not None and api.poll() is None
        attempts.append((now, environment["ZBZS_LAUNCH_WORKER_ID"]))
        number = len(attempts)
        if number == 4:
            raise OSError("sensitive process creation message")
        child = Child(now + (0.25 if number in (1, 3) else 67) if number in (1, 3, 6) else None)
        kids.append((number, child))
        return child

    def wait_ready(child, _check, *_args, **kwargs):
        nonlocal ready_workers
        if child is api:
            return
        assert kwargs["companion"] is api and api.poll() is None
        if len(attempts) in (2, 5):
            raise launch.LaunchFailure("sensitive worker readiness message")
        ready_workers += 1

    def sleep(seconds):
        nonlocal now
        if ready_workers == 4:
            assert api.poll() is None
            raise KeyboardInterrupt
        now += seconds

    monkeypatch.setattr(launch, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "wait_ready", wait_ready)
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(launch, "start_worker_heartbeat_check", lambda _engine, identity: completed_heartbeat_check(identity, "online"))
    monkeypatch.setattr(launch, "mark_worker_stopped", lambda _engine, identity: marked.append((now, identity)))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///test.db"},
                             sqlite_path=None, media_dir=tmp_path)
    args = launch.options(["serve"])
    with pytest.raises(KeyboardInterrupt):
        launch.serve(config, args)

    assert api.terminated and all(child.poll() is not None for _, child in kids)
    assert {number for number, child in kids if child.terminated} == {2, 5, 7}
    identities = [identity for _, identity in attempts]
    assert len(set(identities)) == len(identities) == 7
    assert [identity for _, identity in marked] == [identity for i, identity in enumerate(identities, 1) if i != 4]
    t1, t2, t3, t4, t5, t6, t7 = (time_sent for time_sent, _ in attempts)
    assert (t2 - t1, t3 - t2, t4 - t3, t5 - t4, t6 - t5, t7 - t6) == (6.25, 12, 24.25, 48, 60, 73)
    recorded = capsys.readouterr()
    assert "sensitive" not in recorded.out + recorded.err
    events = [json.loads(line) for line in recorded.out.splitlines()]
    assert events[0]["status"] == "ready"
    assert [event["delay_seconds"] for event in events if event["status"] == "worker_restart_scheduled"] == [6, 12, 24, 48, 60, 6]
    assert sum(event["status"] == "worker_restart_failed" for event in events) == 3


def test_launcher_restarts_live_worker_only_after_two_consecutive_stale_heartbeats(monkeypatch, tmp_path, capsys):
    from app import launch

    now = 0.0
    children = []
    probes = []
    marked = []
    evidence = iter(("stale", "unknown", "stale", "online", "stale", "stale"))

    class Child:
        terminated_at = None

        def poll(self):
            return None if self.terminated_at is None else 0

        def terminate(self):
            self.terminated_at = now

        def wait(self, timeout):
            assert self.poll() == 0

    def spawn(module, _args, environment):
        child = Child()
        children.append((module, environment.get("ZBZS_LAUNCH_WORKER_ID"), child, now))
        return child

    def sleep(seconds):
        nonlocal now
        now += seconds
        if len(children) == 3 or now >= 45:
            assert children[0][2].poll() is None
            raise KeyboardInterrupt

    def probe(_engine, identity):
        state = next(evidence)
        probes.append((now, identity, state))
        return completed_heartbeat_check(identity, state)

    monkeypatch.setattr(launch, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "api_is_ready", lambda *_args: True)
    monkeypatch.setattr(launch, "worker_ready_check", lambda *_args: lambda: True)
    monkeypatch.setattr(launch, "start_worker_heartbeat_check", probe, raising=False)
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(launch, "mark_worker_stopped", lambda _engine, identity: marked.append(identity))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///test.db"},
                             sqlite_path=None, media_dir=tmp_path)

    with pytest.raises(KeyboardInterrupt):
        launch.serve(config, launch.options(["serve"]))

    assert [module for module, _, _, _ in children] == ["uvicorn", "app.worker", "app.worker"]
    (old_id, old, _), (new_id, replacement, restarted_at) = [child[1:] for child in children[1:]]
    assert old_id != new_id and marked == [old_id, new_id]
    assert all(identity == old_id for _, identity, _ in probes)
    assert len(probes) == 6
    assert old.terminated_at >= probes[-1][0]
    assert restarted_at - old.terminated_at == launch.WORKER_RESTART_INITIAL_DELAY
    assert replacement.terminated_at == children[0][2].terminated_at
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["status"] for event in events] == [
        "ready", "worker_heartbeat_stalled", "worker_restart_scheduled", "worker_restarted",
    ]
    assert events[1] == {"status": "worker_heartbeat_stalled", "worker_id": old_id}


def test_worker_heartbeat_distinguishes_stale_missing_and_uncertain(tmp_path, monkeypatch):
    from app import launch

    engine = launch.create_engine_for(launch.Settings(database_url=f"sqlite:///{(tmp_path / 'heartbeat.db').as_posix()}"))
    now = launch.utc_now()
    monkeypatch.setattr(launch, "utc_now", lambda: now)
    try:
        launch.RuntimeWorker.__table__.create(engine)
        with Session(engine) as db, db.begin():
            for identity, seen_at, stopped_at in (
                ("online", now - launch.WORKER_STALE_AFTER + timedelta(microseconds=1), None),
                ("boundary", now - launch.WORKER_STALE_AFTER, None),
                ("future", now + timedelta(seconds=1), None),
                ("stopped", now, now),
            ):
                db.add(launch.RuntimeWorker(id=identity, started_at=seen_at, seen_at=seen_at, stopped_at=stopped_at,
                                            tts_configured=False, model_configured=False))

        assert [launch.worker_heartbeat_state(engine, identity) for identity in
                ("online", "boundary", "future", "stopped", "missing")] == [
            "online", "stale", "unknown", "stale", "stale",
        ]

        def unreadable(*_args):
            raise SQLAlchemyError("database could not be queried")

        monkeypatch.setattr(launch, "Session", unreadable)
        assert launch.worker_heartbeat_state(engine, "online") == "unknown"
    finally:
        engine.dispose()


def test_worker_heartbeat_read_can_wait_without_blocking_the_supervisor(monkeypatch):
    from app import launch

    reading = Event()
    finish = Event()

    def blocked_read(_engine, _identity):
        reading.set()
        assert finish.wait(3)
        return "stale"

    monkeypatch.setattr(launch, "worker_heartbeat_state", blocked_read)
    result = launch.start_worker_heartbeat_check(object(), "owned-worker")
    try:
        assert reading.wait(3) and not result.done()
    finally:
        finish.set()
    assert result.result(timeout=3) == ("owned-worker", "stale")


def test_running_launcher_abandons_worker_retry_if_api_exits_during_backoff(monkeypatch, tmp_path):
    from app import launch

    now = 0.0
    spawned = []
    marked = []

    class Child:
        def __init__(self, exit_at):
            self.exit_at = exit_at

        def poll(self):
            return 1 if now >= self.exit_at else None

        def wait(self, timeout):
            return self.poll()

        def terminate(self):
            raise AssertionError("Child had already exited")

    def spawn(module, _args, _environment):
        spawned.append(module)
        return Child(exit_at=1.0 if module == "uvicorn" else 0.25)

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(launch, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "wait_ready", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(launch, "mark_worker_stopped", lambda _engine, identity: marked.append(identity))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///test.db"},
                             sqlite_path=None, media_dir=tmp_path)
    with pytest.raises(launch.LaunchFailure):
        launch.serve(config, launch.options(["serve"]))
    assert spawned == ["uvicorn", "app.worker"] and len(marked) == 1
    assert now == 1.0


@pytest.mark.parametrize("interruption", ["api_exit", "ctrl_c"])
def test_launcher_cleans_replacement_if_readiness_probe_is_interrupted(monkeypatch, tmp_path, capsys, interruption):
    from app import launch

    now = 0.0
    children = []
    worker_ids = []
    marked = []
    terminated = []
    disposed = []

    class Child:
        def __init__(self, module, exit_at=None):
            self.module = module
            self.exit_at = exit_at

        def poll(self):
            return 47 if self.exit_at is not None and now >= self.exit_at else None

        def terminate(self):
            terminated.append(self.module)
            self.exit_at = now

        def wait(self, timeout):
            assert self.poll() is not None

    def spawn(module, _args, environment):
        exit_at = None
        if module == "app.worker":
            worker_ids.append(environment["ZBZS_LAUNCH_WORKER_ID"])
            if len(worker_ids) == 1:
                exit_at = now + 0.25
        child = Child(module, exit_at)
        children.append(child)
        return child

    def sleep(seconds):
        nonlocal now
        now += seconds

    def worker_ready(_engine, identity):
        assert identity == worker_ids[-1]
        if len(worker_ids) == 1:
            return True
        if interruption == "ctrl_c":
            raise KeyboardInterrupt
        children[0].exit_at = now
        return True

    monkeypatch.setattr(launch, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(launch, "spawn", spawn)
    monkeypatch.setattr(launch, "api_is_ready", lambda *_args: True)
    monkeypatch.setattr(launch, "worker_ready_check", lambda engine, identity: lambda: worker_ready(engine, identity))
    monkeypatch.setattr(launch, "create_engine_for", lambda _settings: SimpleNamespace(dispose=lambda: disposed.append(True)))
    monkeypatch.setattr(launch, "mark_worker_stopped", lambda _engine, identity: marked.append(identity))
    config = SimpleNamespace(mode="source", environment={"ZBZS_DATABASE_URL": "sqlite:///test.db"},
                             sqlite_path=None, media_dir=tmp_path)

    expected = KeyboardInterrupt if interruption == "ctrl_c" else launch.LaunchFailure
    with pytest.raises(expected):
        launch.serve(config, launch.options(["serve"]))

    assert [child.module for child in children] == ["uvicorn", "app.worker", "app.worker"]
    assert all(child.poll() is not None for child in children)
    assert terminated == (["app.worker", "uvicorn"] if interruption == "ctrl_c" else ["app.worker"])
    assert len(set(worker_ids)) == 2 and marked == worker_ids
    assert disposed == [True]
    events = [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()]
    assert events == ["ready", "worker_exited", "worker_restart_scheduled"]


def test_launcher_records_only_its_workers_stop_despite_a_concurrent_sqlite_writer(tmp_path, capsys):
    from app import launch
    from app.db import reserve_sqlite_writer

    engine = launch.create_engine_for(launch.Settings(database_url=f"sqlite:///{(tmp_path / 'launch.db').as_posix()}"))
    worker_model = launch.RuntimeWorker
    worker_model.__table__.create(engine)
    now = launch.utc_now()
    with Session(engine) as db, db.begin():
        for identity in ("owned-worker", "other-worker"):
            db.add(worker_model(id=identity, started_at=now, seen_at=now, tts_configured=False, model_configured=False))

    attempting_update = Event()

    @event.listens_for(engine, "before_cursor_execute")
    def observe_stop_update(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.startswith("UPDATE runtime_workers"):
            attempting_update.set()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with Session(engine) as writer, writer.begin():
                reserve_sqlite_writer(writer)
                stopped = executor.submit(launch.mark_worker_stopped, engine, "owned-worker")
                assert attempting_update.wait(3)
                # Hold the reservation briefly after the stop UPDATE reaches SQLite.
                # A reader-to-writer upgrade fails immediately, while a first write waits.
                wait([stopped], timeout=0.2)
            stopped.result(timeout=3)

        with Session(engine) as db:
            stopped_at = db.get(worker_model, "owned-worker").stopped_at
            assert stopped_at is not None
            assert db.get(worker_model, "other-worker").stopped_at is None
        launch.mark_worker_stopped(engine, "owned-worker")
        with Session(engine) as db:
            assert db.get(worker_model, "owned-worker").stopped_at == stopped_at
        assert capsys.readouterr().err == ""
    finally:
        engine.dispose()
