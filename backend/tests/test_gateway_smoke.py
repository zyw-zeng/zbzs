"""Verify static Web revalidation and the opt-in TLS gateway smoke."""

import hashlib
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from app.config import Settings
from app.main import create_app
from test_runtime import PREFIX, data, login, send


REPO = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def process(args, env, log_path):
    with log_path.open("wb") as log:
        child = subprocess.Popen(args, env=env, cwd=REPO / "backend", stdout=log, stderr=subprocess.STDOUT)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


def await_value(child, read, log_path):
    deadline = time.monotonic() + 15
    while child.poll() is None and time.monotonic() < deadline:
        try:
            value = read()
            if value:
                return value
        except (OSError, httpx.TransportError):
            pass
        time.sleep(0.08)
    pytest.fail("Loopback service did not start\n" + log_path.read_text(encoding="utf-8", errors="replace")[-5000:])


def exercise_web_cache(client):
    root = client.get("/")
    assert root.status_code == 200
    paths = ["/"]
    for match in re.findall(r'(?:src|href)="(/[^"]+\.(?:js|css))"', root.text):
        if match not in paths:
            paths.append(match)
    for path in paths:
        asset = client.get(path)
        assert asset.status_code == 200, path
        assert asset.headers.get("Cache-Control") == "no-cache", path
        etag = asset.headers["ETag"]
        modified = asset.headers["Last-Modified"]
        for condition in ({"If-None-Match": etag}, {"If-Modified-Since": modified}):
            unchanged = client.get(path, headers=condition)
            assert unchanged.status_code == 304, path
            assert unchanged.headers["ETag"] == etag
            assert unchanged.headers["Cache-Control"] == "no-cache"
            assert unchanged.content == b""


def test_web_assets_revalidate():
    settings = Settings(database_url="sqlite+pysqlite:///:memory:", signing_key=uuid4().hex * 2, dev_mode=True)
    with TestClient(create_app(settings)) as client:
        exercise_web_cache(client)


def exercise_playback(client, origin, context):
    exercise_web_cache(client)
    assert "X-ZBZS-Launch-ID" not in client.get("/readyz").headers
    device_url = origin.replace("https://", "wss://", 1) + PREFIX + "/devices/stream"
    with pytest.raises(InvalidStatus) as rejected:
        with connect(device_url, ssl=context, proxy=None, open_timeout=3):
            pytest.fail("Anonymous device gateway connection was accepted")
    assert rejected.value.response.status_code == 403

    admin = login(client, "platform-admin", "loopback-gateway-test-password", "web")
    account = data(send(client, "POST", "/admin/users", admin, {
        "username": "gateway-shop", "workspace_name": "网关联调", "valid_until": "2099-12-31",
    }), 201)
    web = login(client, "gateway-shop", account["initial_password"], "web")
    report = send(client, "GET", "/reports/device-status", web)
    assert report.status_code == 200 and report.headers["Cache-Control"] == "no-store"
    credentials = data(send(client, "POST", "/auth/login", payload={
        "username": "gateway-shop", "password": account["initial_password"], "client": "android",
    }))
    android = data(send(client, "POST", "/auth/refresh", payload={"refresh_token": credentials["refresh_token"]}))["access_token"]
    room = data(send(client, "POST", "/rooms", android, {"room_key": "demo-room", "label": "网关演示房"}), 201)
    draft = send(client, "POST", "/faq", android, {"room_id": room["id"], "question": "能折叠吗", "answer": "可以折叠。"})
    faq = data(draft, 201)
    data(send(client, "POST", f"/faq/{faq['id']}/publish", android, etag=draft.headers["ETag"]))
    install = data(send(client, "POST", "/app/installations", android, {
        "installation_id": str(uuid4()), "label": "网关测试设备",
    }), 201)
    device = data(send(client, "POST", f"/app/installations/{install['id']}/token", android))["device_token"]
    scene = data(send(client, "POST", "/app/sessions", android, {
        "room_id": room["id"], "device_id": install["id"], "mode": "attended",
    }), 201)
    session = f"/app/sessions/{scene['id']}"

    with connect(device_url, ssl=context, proxy=None, open_timeout=3,
                 additional_headers={"Authorization": f"Bearer {device}"}) as stream:
        stream.send(json.dumps({"v": 1, "type": "hello", "payload": {"usb_ready": True, "route": "USB"}}))
        assert json.loads(stream.recv(timeout=3))["type"] == "sync"
        data(send(client, "POST", session + "/controls", android, {"action": "start", "expected_generation": 0}), 202)
        assert json.loads(stream.recv(timeout=3))["payload"]["status"] == "active"
        device = data(send(client, "POST", f"/app/installations/{install['id']}/token", android))["device_token"]
        stream.send(json.dumps({"v": 1, "type": "renew", "payload": {"device_token": device}}))
        assert json.loads(stream.recv(timeout=3))["type"] == "renewed"
        comment = data(send(client, "POST", session + "/fixture-comments", android, {"text": "能折叠吗"}))
        play = json.loads(stream.recv(timeout=3))
        assert play["type"] == "play" and play["task_id"] == comment["task_id"]
        media_path = f"/devices/media/{play['task_id']}?task_id={play['task_id']}"
        assert send(client, "GET", media_path).status_code == 401
        media = send(client, "GET", media_path, device)
        assert media.status_code == 200 and media.headers["content-type"].startswith("audio/wav")
        assert media.headers["Cache-Control"] == "private, no-store"
        assert hashlib.sha256(media.content).hexdigest() == play["payload"]["sha256"]
        listener_path = f"/reports/sessions/{scene['id']}/listener-checks"
        observed = data(send(client, "POST", listener_path, web, {"task_id": play["task_id"], "result": "not_audible"}), 201)
        before = data(send(client, "GET", listener_path, android))
        before_task, = before["items"]
        assert before["source"] == "fixture" and before_task["device_completed_at"] is None
        assert before_task["latest_check"]["id"] == observed["id"]
        identity = {key: play[key] for key in ("session_id", "task_id", "generation", "lease_id")}
        for index, status in enumerate(("accepted", "playing", "completed"), 1):
            stream.send(json.dumps({"v": 1, "type": "playback_ack", **identity, "event_id": str(uuid4()),
                                    "ack_seq": index, "payload": {"status": status}}))
        for _ in range(30):
            traces = data(send(client, "GET", session + "/diagnostics", android))["traces"]
            if traces and traces[0]["completed_at"]:
                break
            time.sleep(0.02)
        assert traces[0]["task_id"] == play["task_id"] and traces[0]["completed_at"]
        after_task, = data(send(client, "GET", listener_path, android))["items"]
        assert datetime.fromisoformat(after_task["device_completed_at"]) == datetime.fromisoformat(traces[0]["completed_at"])
        assert after_task["latest_check"]["result"] == "not_audible" and after_task["check_count"] == 1


def test_https_wss_and_media_through_caddy(tmp_path):
    caddy = os.getenv("ZBZS_TEST_CADDY")
    if not caddy:
        pytest.skip("Set ZBZS_TEST_CADDY to run the real reverse-proxy smoke test")
    caddy = str(Path(caddy).resolve(strict=True))
    api_port, edge_port = free_port(), free_port()
    while edge_port == api_port:
        edge_port = free_port()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("ZBZS_")}
    env.update({
        "ZBZS_DATABASE_URL": "sqlite+pysqlite:///" + (tmp_path / "gateway.sqlite3").as_posix(),
        "ZBZS_MEDIA_DIR": str(tmp_path / "media"), "ZBZS_DEV_MODE": "1", "ZBZS_DEMO_GRANTS": "1",
        "ZBZS_FIXTURE_SOURCE": "1", "ZBZS_SIGNING_KEY": uuid4().hex + uuid4().hex,
        "ZBZS_BOOTSTRAP_ADMIN_USERNAME": "platform-admin", "ZBZS_BOOTSTRAP_ADMIN_PASSWORD": "loopback-gateway-test-password",
        "ZBZS_LAUNCH_API_ID": str(uuid4()), "ZBZS_PUBLIC_ADDRESS": f"localhost:{edge_port}",
        "ZBZS_EDGE_UPSTREAM": f"127.0.0.1:{api_port}",
    })
    storage = tmp_path / "caddy-store"
    config = (REPO / "deploy/Caddyfile").read_text(encoding="utf-8")
    config = config.replace("{\n", f'{{\n\tskip_install_trust\n\tpersist_config off\n\tauto_https disable_redirects\n\tstorage file_system "{storage.as_posix()}"\n', 1)
    site = "https://{$ZBZS_PUBLIC_ADDRESS} {"
    assert site in config
    config = config.replace(site, site + "\n\tbind 127.0.0.1\n\ttls internal", 1)
    config_file = tmp_path / "Caddyfile"
    config_file.write_text(config, encoding="utf-8")
    api_log, edge_log = tmp_path / "api.log", tmp_path / "edge.log"
    origin = "https://" + env["ZBZS_PUBLIC_ADDRESS"]
    root = storage / "pki/authorities/local/root.crt"

    with process([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port)], env, api_log) as api:
        with httpx.Client(base_url=f"http://127.0.0.1:{api_port}", trust_env=False, timeout=1) as backend:
            await_value(api, lambda: backend.get("/readyz").headers.get("X-ZBZS-Launch-ID") == env["ZBZS_LAUNCH_API_ID"], api_log)
        with process([caddy, "run", "--config", str(config_file), "--adapter", "caddyfile"], env, edge_log) as edge:
            def tls_ready():
                context = ssl.create_default_context(cafile=str(root))
                with httpx.Client(base_url=origin, verify=context, trust_env=False, timeout=1) as client:
                    return context if client.get("/readyz").status_code == 200 else None

            context = await_value(edge, tls_ready, edge_log)
            with httpx.Client(base_url=origin, trust_env=False, timeout=3) as untrusted:
                with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                    untrusted.get("/healthz")
            with httpx.Client(base_url=origin, verify=context, trust_env=False, timeout=3) as client:
                exercise_playback(client, origin, context)
