#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播助手 · 本机运维监控台（仅标准库，不依赖后端依赖）。

职责：
  * 托管监控页面 console.html
  * 通过已有的 start-local.ps1 / stop-local.ps1 启动、停止、重启后端服务
  * 读取后端日志（stdout / stderr）并支持下载、清空

启动：
  python manage\\console_server.py --open
  或双击项目根目录的 start-console.bat
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_HTML = Path(__file__).resolve().parent / "console.html"
TEMP_DIR = Path(os.environ.get("TEMP") or os.environ.get("TMP") or str(PROJECT_ROOT / "backend" / "data"))

API_HOST = "127.0.0.1"
API_PORT = 8010
CONSOLE_PORT = 8090


def _decode(data: bytes) -> str:
    """日志可能混用 UTF-8 与 Windows 本地编码（GBK），逐级回退解码。"""
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def http_get(url: str, timeout: float = 2.0) -> tuple[int, str, float]:
    """返回 (状态码, 响应文本, 耗时秒)。"""
    started = time.monotonic()
    try:
        with urlopen(Request(url), timeout=timeout) as resp:
            body = resp.read(4096)
            return resp.status, _decode(body), time.monotonic() - started
    except Exception as exc:  # noqa: BLE001
        return 0, type(exc).__name__, time.monotonic() - started


def powershell(script: str, timeout: float = 20.0) -> str:
    """执行一段 PowerShell 并返回标准输出文本（忽略错误输出）。"""
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, timeout=timeout,
    )
    return _decode(proc.stdout or b"")


def find_processes() -> list[dict]:
    """返回本项目的 Python 进程（app.launch / app.worker / uvicorn app.main）。"""
    script = (
        "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Name -in @('python.exe','pythonw.exe') -and "
        "($_.CommandLine -match 'app\\.launch' -or $_.CommandLine -match 'app\\.worker' -or "
        "$_.CommandLine -match 'uvicorn\\s+app\\.main') } | "
        "ForEach-Object { [PSCustomObject]@{ pid=[int]$_.ProcessId; cmd=$_.CommandLine } } | "
        "ConvertTo-Json -Compress -Depth 2"
    )
    out = powershell(script).strip()
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    return [d for d in data if isinstance(d, dict)]


class ConsoleServer:
    def __init__(self, mode: str, env_file: str, api_port: int, console_port: int):
        self.mode = mode
        self.env_file = env_file
        self.api_port = api_port
        self.console_port = console_port
        self.launch_proc: subprocess.Popen | None = None
        self._up_since: float | None = None
        self._proc_cache: tuple[float, list[dict]] = (0.0, [])
        self._lock = threading.Lock()

    # ---- 路径 ----
    def api_log(self) -> Path:
        return TEMP_DIR / f"zbzs-api-{self.api_port}.log"

    def api_err_log(self) -> Path:
        return TEMP_DIR / f"zbzs-api-{self.api_port}.err.log"

    def launch_log(self) -> Path:
        return TEMP_DIR / f"zbzs-console-launch-{self.api_port}.log"

    # ---- 探测 ----
    def probe(self, path: str) -> tuple[int, str, float]:
        return http_get(f"http://{API_HOST}:{self.api_port}{path}")

    def is_running(self) -> bool:
        code, _, _ = self.probe("/readyz")
        return code == 200

    # ---- 状态 ----
    def processes(self) -> list[dict]:
        now = time.monotonic()
        with self._lock:
            if now - self._proc_cache[0] < 5.0:
                return self._proc_cache[1]
        procs = find_processes()
        with self._lock:
            self._proc_cache = (time.monotonic(), procs)
        return procs

    def status(self) -> dict:
        ready_code, ready_body, ready_ms = self.probe("/readyz")
        health_code, _, health_ms = self.probe("/healthz")
        running = ready_code == 200
        now = time.monotonic()
        if running and self._up_since is None:
            self._up_since = now
        elif not running:
            self._up_since = None

        procs = self.processes()
        stdout = self.api_log()
        stderr = self.api_err_log()

        def file_info(p: Path) -> dict:
            if p.exists():
                return {"path": str(p), "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)}
            return {"path": str(p), "size": 0, "mtime": None}

        launch_alive = self.launch_proc is not None and self.launch_proc.poll() is None
        state = "running" if running else ("starting" if launch_alive else "stopped")

        return {
            "as_of": int(time.time()),
            "state": state,
            "api": {
                "host": API_HOST,
                "port": self.api_port,
                "web_url": f"http://{API_HOST}:{self.api_port}/",
                "api_url": f"http://{API_HOST}:{self.api_port}/api/v1/live",
            },
            "probes": {
                "readyz": {"ok": ready_code == 200, "status": ready_code, "ms": round(ready_ms * 1000)},
                "healthz": {"ok": health_code == 200, "status": health_code, "ms": round(health_ms * 1000)},
            },
            "mode": self.mode,
            "env_file": self.env_file or (str(PROJECT_ROOT / "backend" / ".env") if self.mode == "env" else "(demo 临时配置)"),
            "console_port": self.console_port,
            "uptime_seconds": int(now - self._up_since) if self._up_since else 0,
            "processes": procs,
            "logs": {"stdout": file_info(stdout), "stderr": file_info(stderr)},
            "demo_hint": "demo_admin / Demo-admin-pass-123" if self.mode == "demo" else None,
        }

    # ---- 日志 ----
    @staticmethod
    def _tail_bytes(path: Path, max_bytes: int = 1024 * 1024) -> bytes:
        if not path.exists():
            return b""
        size = path.stat().st_size
        if size == 0:
            return b""
        with path.open("rb") as fh:
            if size <= max_bytes:
                fh.seek(0)
                return fh.read()
            fh.seek(size - max_bytes)
            return fh.read()

    def tail_log(self, which: str, lines: int) -> dict:
        path = self.api_log() if which == "out" else self.api_err_log()
        data = self._tail_bytes(path)
        text = _decode(data)
        all_lines = text.splitlines()
        tail = all_lines[-lines:] if lines > 0 else all_lines
        return {
            "file": which,
            "path": str(path),
            "size": path.stat().st_size if path.exists() else 0,
            "mtime": int(path.stat().st_mtime) if path.exists() else None,
            "lines": tail,
        }

    # ---- 控制 ----
    def _start_ps_args(self) -> list[str]:
        args = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(PROJECT_ROOT / "start-local.ps1"),
            "-Mode", self.mode,
        ]
        if self.mode == "env" and self.env_file:
            args += ["-EnvFile", self.env_file]
        if self.api_port != API_PORT:
            args += ["-ApiPort", str(self.api_port)]
        return args

    def _stop_ps_args(self) -> list[str]:
        args = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(PROJECT_ROOT / "stop-local.ps1"),
        ]
        if self.api_port != API_PORT:
            args += ["-Port", str(self.api_port)]
        return args

    def start(self) -> dict:
        if self.is_running():
            return {"ok": True, "action": "start", "message": "服务已在运行。"}
        if self.launch_proc is not None and self.launch_proc.poll() is None:
            return {"ok": True, "action": "start", "message": "启动脚本正在执行中。"}
        launch_log = self.launch_log()
        with launch_log.open("ab") as fh:
            self.launch_proc = subprocess.Popen(
                self._start_ps_args(),
                cwd=str(PROJECT_ROOT),
                stdout=fh, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        return {"ok": True, "action": "start", "message": "已发起启动，正在等待就绪…", "launch_log": str(launch_log)}

    def stop(self) -> dict:
        if self.launch_proc is not None and self.launch_proc.poll() is None:
            try:
                self.launch_proc.terminate()
            except Exception:
                pass
        out = subprocess.run(self._stop_ps_args(), capture_output=True, timeout=40)
        text = _decode(out.stdout or b"") or _decode(out.stderr or b"")
        return {"ok": True, "action": "stop", "message": text.strip() or "已执行停止脚本。"}

    def restart(self) -> dict:
        stop_result = self.stop()
        time.sleep(1.0)
        start_result = self.start()
        return {"ok": True, "action": "restart", "stop": stop_result["message"], "start": start_result["message"]}

    def clear_logs(self) -> dict:
        for path in (self.api_log(), self.api_err_log()):
            if path.exists():
                path.write_bytes(b"")
        return {"ok": True, "action": "clear", "message": "日志已清空。"}

    def open_web(self) -> dict:
        webbrowser.open(f"http://{API_HOST}:{self.api_port}/")
        return {"ok": True, "action": "open_web", "message": "已在默认浏览器打开网页后台。"}


class ConsoleHandler(BaseHTTPRequestHandler):
    server_version = "zbzs-console/1.0"

    # 子类注入
    console: ConsoleServer = None  # type: ignore[assignment]

    def log_message(self, fmt, *args):  # 静默访问日志
        pass

    # ---- 工具 ----
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200):
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _ok(self, data):
        self._json({"ok": True, **data} if isinstance(data, dict) else data)

    def _parse_qs(self) -> dict:
        return parse_qs(urlparse(self.path).query)

    # ---- 路由 ----
    def do_GET(self):
        path = urlparse(self.path).path
        qs = self._parse_qs()
        try:
            if path == "/":
                html = CONSOLE_HTML.read_bytes()
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/api/status":
                self._json(self.console.status())
            elif path == "/api/logs":
                which = qs.get("file", ["out"])[0]
                lines = int(qs.get("lines", ["300"])[0])
                self._json(self.console.tail_log(which, lines))
            elif path == "/api/logs/download":
                which = qs.get("file", ["out"])[0]
                pathobj = self.console.api_log() if which == "out" else self.console.api_err_log()
                data = pathobj.read_bytes() if pathobj.exists() else b""
                name = f"zbzs-{which}-{self.console.api_port}.log"
                self._send(200, data, "text/plain; charset=utf-8",
                           {"Content-Disposition": f'attachment; filename="{name}"'})
            else:
                self._json({"ok": False, "error": "not_found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            handlers = {
                "/api/start": self.console.start,
                "/api/stop": self.console.stop,
                "/api/restart": self.console.restart,
                "/api/logs/clear": self.console.clear_logs,
                "/api/open-web": self.console.open_web,
            }
            fn = handlers.get(path)
            if fn is None:
                self._json({"ok": False, "error": "not_found"}, 404)
                return
            self._json(fn())
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)}, 500)


def main(argv=None):
    parser = argparse.ArgumentParser(description="直播助手本机运维监控台")
    parser.add_argument("--console-port", type=int, default=CONSOLE_PORT, help="监控台端口，默认 8090")
    parser.add_argument("--api-port", type=int, default=API_PORT, help="被监控的后端 API 端口，默认 8010")
    parser.add_argument("--mode", choices=["demo", "env"], default="demo", help="启动模式，默认 demo")
    parser.add_argument("--env-file", default="", help="env 模式下的配置文件路径")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args(argv)

    console = ConsoleServer(args.mode, args.env_file, args.api_port, args.console_port)
    ConsoleHandler.console = console

    server = ThreadingHTTPServer((API_HOST, args.console_port), ConsoleHandler)
    print(f"直播助手监控台已启动  http://{API_HOST}:{args.console_port}/")
    print(f"被监控后端           http://{API_HOST}:{args.api_port}/  (模式: {args.mode})")
    print("按 Ctrl+C 退出监控台（不会停止后端服务）。")
    if args.open:
        threading.Timer(0.4, lambda: webbrowser.open(f"http://{API_HOST}:{args.console_port}/")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n监控台已退出。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
