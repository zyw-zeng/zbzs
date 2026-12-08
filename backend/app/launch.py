"""Start the API and worker from an explicit, shared environment profile."""

import argparse
import asyncio
import json
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .adapters.douyinlive import DouyinLiveAdapter, ServiceProbe
from .config import Settings
from .db import as_utc, create_engine_for, new_id, start_background_call, utc_now
from .launch_config import LaunchConfigError, load_environment, validate_environment
from .runtime_models import RuntimeWorker
from .worker_health import WORKER_STALE_AFTER


BACKEND_DIR = Path(__file__).resolve().parent.parent
TOOLS = ("preflight", "provision", "retention", "prewarm_faq", "prewarm_narration", "notify_operations", "prepare_restore")
PROCESS_POLL_INTERVAL = 0.25
# Leave the previous worker's five-second source leases time to expire.
WORKER_RESTART_INITIAL_DELAY = 6.0
WORKER_RESTART_MAX_DELAY = 60.0
WORKER_RESTART_HEALTHY_SECONDS = 60.0
WORKER_HEARTBEAT_POLL_SECONDS = 3.0
WORKER_HEARTBEAT_STALE_READS = 2
WORKER_HEARTBEAT_STATEMENT_TIMEOUT = text("SET LOCAL statement_timeout = '1500ms'")
WORKER_DB_CONNECT_SECONDS = 3
WORKER_STOP_RECORD_SECONDS = 2


class LaunchFailure(RuntimeError):
    pass


def options(argv):
    parser = argparse.ArgumentParser(prog="python -m app.launch", description="使用同一配置启动直播助手。")
    parser.add_argument("--env-file", type=Path, help="显式指定配置文件")
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("check", help="验证配置值，默认不发起网络请求")
    check.add_argument("--probe-source", action="store_true", help="检查评论源服务认证、版本和能力，不查询房间")
    commands.add_parser("migrate", help="将指定数据库迁移到当前版本")
    start = commands.add_parser("serve", help="启动 API 和适用的独立 worker")
    start.add_argument("--host", default="127.0.0.1")
    start.add_argument("--port", type=int, default=8010)
    start.add_argument("--startup-timeout", type=int, default=20, help="各进程启动等待秒数")
    start.add_argument("--migrate", action="store_true", help="启动前执行数据库迁移")
    start.add_argument("--reload", action="store_true", help="开发模式：后端代码变更时自动重启 API")
    start.add_argument("--verify-only", action="store_true", help="启动验证完成后关闭本次创建的进程")
    run = commands.add_parser("run", help="将同一配置传给运维工具")
    run.add_argument("tool", choices=TOOLS)
    run.add_argument("parameters", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.action == "serve" and (not 1 <= args.port <= 65535 or not 1 <= args.startup_timeout <= 120):
        parser.error("端口须在 1–65535 之间，启动等待须在 1–120 秒之间")
    return args


def spawn(module, args, environment):
    return subprocess.Popen([sys.executable, "-m", module, *args], cwd=BACKEND_DIR, env=environment)


def run_module(module, args, environment) -> int:
    return subprocess.run([sys.executable, "-m", module, *args], cwd=BACKEND_DIR, env=environment, check=False).returncode


def api_is_ready(host, port, identity):
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    connection = HTTPConnection(target, port, timeout=0.5)
    try:
        connection.request("GET", "/readyz")
        response = connection.getresponse()
        return response.status == 200 and response.getheader("X-ZBZS-Launch-ID") == identity
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def worker_heartbeat_state(engine, identity):
    try:
        with Session(engine) as db:
            if engine.dialect.name == "postgresql":
                db.execute(WORKER_HEARTBEAT_STATEMENT_TIMEOUT)
            row = db.get(RuntimeWorker, identity)
            if row is None:
                return "stale"
            now = utc_now()
            seen_at = as_utc(row.seen_at)
            if seen_at > now:
                return "unknown"
            return "stale" if row.stopped_at is not None or seen_at <= now - WORKER_STALE_AFTER else "online"
    except SQLAlchemyError:
        return "unknown"


def start_worker_heartbeat_check(engine, identity):
    def read():
        try:
            return identity, worker_heartbeat_state(engine, identity)
        except Exception:
            # A diagnostic read failure cannot interrupt the API supervisor.
            return identity, "unknown"

    return start_background_call("zbzs-worker-heartbeat", read)


def poll_readiness(start_check, is_ready=bool):
    pending = None

    def check():
        nonlocal pending
        if pending is None:
            pending = start_check()
        if not pending.done():
            return False
        completed, pending = pending, None
        return is_ready(completed.result())

    return check


def api_ready_check(host, port, identity):
    # A peer can continually send partial headers and avoid the socket inactivity timeout.
    return poll_readiness(lambda: start_background_call("zbzs-api-readiness", lambda: api_is_ready(host, port, identity)))


def api_ready_no_identity(host, port):
    """--reload 模式下 uvicorn 会拉起独立 server 进程，身份头可能不匹配，只检查 200。"""
    target = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    connection = HTTPConnection(target, port, timeout=2.0)
    try:
        connection.request("GET", "/readyz")
        response = connection.getresponse()
        return response.status == 200
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def worker_ready_check(engine, identity):
    return poll_readiness(lambda: start_worker_heartbeat_check(engine, identity),
                          lambda result: result == (identity, "online"))


def mark_worker_stopped(engine, identity):
    def record():
        with Session(engine) as db, db.begin():
            if engine.dialect.name == "postgresql":
                db.execute(WORKER_HEARTBEAT_STATEMENT_TIMEOUT)
            db.execute(update(RuntimeWorker)
                       .where(RuntimeWorker.id == identity, RuntimeWorker.stopped_at.is_(None))
                       .values(stopped_at=utc_now()))

    try:
        start_background_call("zbzs-worker-stop-record", record).result(timeout=WORKER_STOP_RECORD_SECONDS)
    except (TimeoutError, SQLAlchemyError):
        print("后台进程已退出，暂未确认停止记录。心跳状态将按到期时间更新。", file=sys.stderr)


def wait_ready(child, check, seconds, label, *, companion=None):
    def require_running():
        if child.poll() is not None or companion is not None and companion.poll() is not None:
            raise LaunchFailure(f"{label}启动时有进程提前退出。")

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        require_running()
        if check():
            require_running()
            if time.monotonic() < deadline:
                return
        time.sleep(min(0.15, max(0, deadline - time.monotonic())))
    raise LaunchFailure(f"未在规定时间内观察到{label}就绪。")


def stop_children(children) -> None:
    for child in reversed(children):
        if child.poll() is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass
    for child in reversed(children):
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)


def wait_for_retry(api, delay):
    deadline = time.monotonic() + delay
    while api.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(PROCESS_POLL_INTERVAL, remaining))
    return False


def worker_event(status, **details):
    print(json.dumps({"status": status, **details}), flush=True)


def check_source_service(environment) -> ServiceProbe:
    if not environment["ZBZS_DOUYINLIVE_HTTP_URL"]:
        return ServiceProbe("not_configured")
    adapter = DouyinLiveAdapter(environment["ZBZS_DOUYINLIVE_HTTP_URL"], environment["ZBZS_DOUYINLIVE_WS_URL"],
                               environment["ZBZS_DOUYINLIVE_API_KEY"])
    return asyncio.run(adapter.probe_service())


def verify_media_storage(directory: Path) -> None:
    probe_id = new_id()
    source = directory / f"{probe_id}.{new_id()}.tmp"
    target = directory / f"{probe_id}.wav"
    sample = b"zbzs-private-media-check"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as cleanup:
            with source.open("xb") as probe:
                cleanup.callback(source.unlink, missing_ok=True)
                probe.write(sample)
            with target.open("xb"):
                cleanup.callback(target.unlink, missing_ok=True)
            source.replace(target)
            if target.read_bytes() != sample:
                raise OSError("Media write did not round-trip")
    except OSError:
        raise LaunchFailure("私有音频目录无法完成文件读写检查，请核对 ZBZS_MEDIA_DIR 及目录权限。") from None


def serve(config, args):
    if args.migrate and run_module("app.schema", [], config.environment):
        raise LaunchFailure("数据库迁移失败，服务未启动。")
    if config.sqlite_path:
        config.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    verify_media_storage(config.media_dir)
    api_id = new_id()
    api = worker = worker_id = worker_engine = None
    heartbeat_check = None
    heartbeat_deadline = next_heartbeat_at = 0.0
    stale_reads = 0

    def start_worker():
        nonlocal worker, worker_id, next_heartbeat_at, stale_reads
        worker_id = new_id()
        worker = spawn("app.worker", [], {**config.environment, "ZBZS_LAUNCH_WORKER_ID": worker_id})
        wait_ready(worker, worker_ready_check(worker_engine, worker_id), args.startup_timeout, "worker", companion=api)
        started = time.monotonic()
        next_heartbeat_at = started + WORKER_HEARTBEAT_POLL_SECONDS
        stale_reads = 0
        return started + WORKER_RESTART_HEALTHY_SECONDS

    def retire_worker():
        nonlocal worker, worker_id, heartbeat_check
        if worker is not None:
            stop_children([worker])
            mark_worker_stopped(worker_engine, worker_id)
        worker = worker_id = None
        heartbeat_check = None

    try:
        uvicorn_args = ["app.main:app", "--host", args.host, "--port", str(args.port)]
        if args.reload:
            uvicorn_args.append("--reload")
        api = spawn("uvicorn", uvicorn_args,
                    {**config.environment, "ZBZS_LAUNCH_API_ID": api_id})
        if args.reload:
            # 热更新模式下 server 由 reloader 独立拉起，放宽就绪判定与超时。
            startup_check = poll_readiness(lambda: start_background_call(
                "zbzs-api-readiness", lambda: api_ready_no_identity(args.host, args.port)))
            startup_timeout = max(args.startup_timeout, 60)
        else:
            startup_check = api_ready_check(args.host, args.port, api_id)
            startup_timeout = args.startup_timeout
        wait_ready(api, startup_check, startup_timeout, "API")
        if config.mode == "source":
            url = make_url(config.environment["ZBZS_DATABASE_URL"])
            if url.get_backend_name() == "postgresql":
                url = url.update_query_dict({"connect_timeout": str(WORKER_DB_CONNECT_SECONDS)})
            worker_engine = create_engine_for(Settings(database_url=url.render_as_string(hide_password=False)))
            next_health_check = start_worker()
        print(json.dumps({"status": "ready", "mode": config.mode, "api": "ready",
                          "worker": "ready" if config.mode == "source" else "not_needed"}), flush=True)
        if args.verify_only:
            return 0
        # On Windows, ``uvicorn --reload`` restarts its worker by sending
        # CTRL_C_EVENT to the whole console process group (see uvicorn's
        # BaseReload.restart), which also reaches this supervisor and would
        # otherwise interrupt it and take down the entire stack. Ignore SIGINT
        # while supervising; a genuine shutdown is still detected because the
        # uvicorn process exits and ``api.poll()`` becomes non-None.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        delay = WORKER_RESTART_INITIAL_DELAY
        while api.poll() is None:
            if worker_engine is None:
                time.sleep(PROCESS_POLL_INTERVAL)
                continue
            if worker is not None:
                exit_code = worker.poll()
                if exit_code is None:
                    now = time.monotonic()
                    if heartbeat_check is not None:
                        if now > heartbeat_deadline:
                            stale_reads = 0
                        if heartbeat_check.done():
                            observed_id, state = heartbeat_check.result()
                            heartbeat_check = None
                            if observed_id == worker_id and now <= heartbeat_deadline:
                                stale_reads = stale_reads + 1 if state == "stale" else 0
                                if state == "online" and now >= next_health_check:
                                    delay = WORKER_RESTART_INITIAL_DELAY
                    if stale_reads < WORKER_HEARTBEAT_STALE_READS:
                        if heartbeat_check is None and now >= next_heartbeat_at:
                            heartbeat_check = start_worker_heartbeat_check(worker_engine, worker_id)
                            heartbeat_deadline = next_heartbeat_at = now + WORKER_HEARTBEAT_POLL_SECONDS
                        time.sleep(PROCESS_POLL_INTERVAL)
                        continue
                    worker_event("worker_heartbeat_stalled", worker_id=worker_id)
                else:
                    worker_event("worker_exited", worker_id=worker_id, exit_code=exit_code)
                retire_worker()
            worker_event("worker_restart_scheduled", delay_seconds=delay)
            if not wait_for_retry(api, delay):
                break
            delay = min(WORKER_RESTART_MAX_DELAY, delay * 2)
            try:
                next_health_check = start_worker()
            except (LaunchFailure, OSError, subprocess.SubprocessError) as error:
                failed_worker_id = worker_id
                retire_worker()
                if api.poll() is not None:
                    break
                worker_event("worker_restart_failed", worker_id=failed_worker_id,
                             reason="not_ready" if isinstance(error, LaunchFailure) else "start_error")
            else:
                worker_event("worker_restarted", worker_id=worker_id)
        raise LaunchFailure("API 进程提前退出，已停止同批启动的其他进程。")
    finally:
        try:
            stop_children([child for child in (api, worker) if child is not None])
            if worker is not None and worker.poll() is not None:
                mark_worker_stopped(worker_engine, worker_id)
        finally:
            if worker_engine is not None:
                worker_engine.dispose()


def main(argv=None) -> int:
    args = options(argv)
    try:
        environment = load_environment(args.env_file)
        if args.action == "run":
            return run_module(f"app.{args.tool}", args.parameters, environment)
        if args.action == "migrate":
            return run_module("app.schema", [], environment)
        config = validate_environment(environment, backend_dir=BACKEND_DIR)
        if args.action == "check":
            result = {"status": "valid", "mode": config.mode, "database": config.database_kind}
            if args.probe_source:
                probe = check_source_service(config.environment)
                result["source_probe"] = {"status": probe.status, "tag": probe.tag}
                if probe.status != "ready":
                    result["status"] = "invalid"
            print(json.dumps(result))
            return 0 if result["status"] == "valid" else 2
        return serve(config, args)
    except (LaunchConfigError, LaunchFailure) as error:
        print(str(error), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except (OSError, SQLAlchemyError, subprocess.SubprocessError):
        print("无法启动或收束本次服务，请核对目录、资源占用及运行日志。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
