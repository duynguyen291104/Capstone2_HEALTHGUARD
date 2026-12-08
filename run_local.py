"""Start HealthGuard API, worker, web and optional AI with one shared Telegram receiver."""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import secrets
import socket
import subprocess
import sys
import threading
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parent
BACKEND_DIR = ROOT / "BE"
FRONTEND_DIR = ROOT / "FE"
ENV_PATH = BACKEND_DIR / ".env"
PYTHON = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
AI_DIR = ROOT / "AI"
AI_PYTHON = AI_DIR / ".venv" / "Scripts" / "python.exe"
SSH = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
TASKKILL = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "taskkill.exe"
PORTABLE_NODE = Path(os.environ.get("LOCALAPPDATA", "")) / "HealthGuardTools" / "node-v24.19.0-win-x64"
NEXT_CLI = FRONTEND_DIR / "node_modules" / "next" / "dist" / "bin" / "next"
TUNNEL_URL_PATTERN = re.compile(r"https://[a-z0-9.-]+\.lhr\.life")
TELEGRAM_ENV_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOT_USERNAME", "TELEGRAM_WEBHOOK_SECRET")


def load_env() -> dict[str, str]:
    if not ENV_PATH.is_file():
        raise RuntimeError("Không tìm thấy BE/.env. Hãy cấu hình backend trước khi chạy.")
    # Match backend settings: dotenv quotes/comments plus OS environment priority.
    values = {key: value for key, value in dotenv_values(ENV_PATH, encoding="utf-8-sig").items() if value is not None}
    for key in set(values) | set(TELEGRAM_ENV_KEYS):
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise RuntimeError(f"Không tìm thấy {label}: {path}")


def require_free_port(port: int) -> None:
    for host in ("127.0.0.1", "::1"):
        try:
            connection = socket.create_connection((host, port), timeout=.5)
        except OSError:
            continue
        connection.close()
        raise RuntimeError(
            f"Cổng {port} đang được sử dụng. Hãy đóng cửa sổ HealthGuard cũ hoặc ứng dụng dùng cổng này rồi chạy lại."
        )


def require_running(processes: list[tuple[str, subprocess.Popen]]) -> None:
    for label, process in processes:
        code = process.poll()
        if code is not None:
            raise RuntimeError(f"{label} đã dừng (mã {code}). Xem lỗi phía trên để xử lý.")


def wait_for_http(url: str, label: str, processes: list[tuple[str, subprocess.Popen]], timeout_seconds: float = 45) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        require_running(processes)
        try:
            with urllib.request.urlopen(url, timeout=min(2, max(.1, deadline - time.monotonic()))) as response:
                if response.status == 200:
                    if label == "FallGuard AI":
                        try:
                            health = json.load(response)
                        except (ValueError, TypeError):
                            raise RuntimeError("AI trả về health không hợp lệ.") from None
                        if health.get("fallback_model") is not False or health.get("status") != "ok":
                            raise RuntimeError("AI chưa tải được model thật hoặc database AI chưa sẵn sàng. Kiểm tra checkpoint/dependencies AI trước khi demo.")
                    require_running(processes)
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(min(.5, max(0, deadline - time.monotonic())))
    require_running(processes)
    raise RuntimeError(f"{label} chưa sẵn sàng tại {url}. Xem lỗi phía trên rồi thử lại.")


def stream_lines(process: subprocess.Popen[str], output: queue.Queue[str | None]) -> None:
    assert process.stdout is not None
    try:
        for line in process.stdout:
            try:
                output.put_nowait(line)
            except queue.Full:
                pass  # Keep draining SSH output after the tunnel URL was found.
    except (OSError, ValueError):
        pass
    finally:
        try:
            output.put_nowait(None)
        except queue.Full:
            pass


def wait_for_tunnel(process: subprocess.Popen[str], timeout_seconds: float = 30) -> str:
    output: queue.Queue[str | None] = queue.Queue(maxsize=100)
    threading.Thread(target=stream_lines, args=(process, output), daemon=True).start()
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            line = output.get(timeout=min(1, max(.1, deadline - time.monotonic())))
        except queue.Empty:
            if process.poll() is not None:
                break
            continue
        if line is None:
            break
        match = TUNNEL_URL_PATTERN.search(line)
        if match:
            return match.group(0)
    raise RuntimeError("Không tạo được HTTPS tunnel cho Telegram")


def set_telegram_webhook(env: dict[str, str], public_url: str) -> None:
    token, secret = env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not token or not secret:
        raise RuntimeError("Telegram chưa có bot token hoặc webhook secret")
    body = urllib.parse.urlencode({
        "url": f"{public_url}/api/v1/integrations/telegram/webhook", "secret_token": secret,
        "allowed_updates": json.dumps(["message", "callback_query"]),
        # Telegram's default keeps pending updates, including unused link codes.
    }).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/setWebhook", data=body, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
    except (OSError, urllib.error.URLError, ValueError):
        # Never include the request URL/exception: it contains the bot token.
        raise RuntimeError("Không đăng ký được Telegram webhook") from None
    if not isinstance(result, dict) or not result.get("ok"):
        raise RuntimeError("Telegram từ chối webhook")


def integrated_environments(values, child_env):
    """One bot lives in BE; never inherit standalone AI recipients or pollers."""
    key = values.get("FALLGUARD_SERVICE_KEY") or child_env.get("FALLGUARD_SERVICE_KEY")
    if not key:
        key_path = AI_DIR / "runtime" / ".healthguard-service.key"
        key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with key_path.open("x", encoding="ascii") as handle:
                handle.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        key = key_path.read_text(encoding="ascii").strip()
    if len(key) < 32:
        raise RuntimeError("FALLGUARD_SERVICE_KEY phải dài ít nhất 32 ký tự.")
    child_env.update({"FALLGUARD_SERVICE_KEY": key, "FALLGUARD_BASE_URL": "http://127.0.0.1:8010",
                      "FALLGUARD_BROWSER_URL": "http://localhost:8010", "WORKER_POLL_SECONDS": "5"})
    ai_env = os.environ.copy()
    for name in (*TELEGRAM_ENV_KEYS, "JWT_SECRET", "DATABASE_URL"):
        ai_env.pop(name, None)
    ai_env["PYTHONIOENCODING"] = "utf-8"
    for file in (ROOT / ".env", AI_DIR / ".env"):
        if file.is_file():
            for name, value in dotenv_values(file, encoding="utf-8-sig").items():
                if name.startswith("FALLGUARD_") and value is not None and name not in os.environ:
                    ai_env[name] = value
    ai_env.update({"HEALTHGUARD_INTEGRATED": "1", "HEALTHGUARD_API_URL": "http://127.0.0.1:8000",
                   "HEALTHGUARD_SERVICE_KEY": key, "PYTHONPATH": os.pathsep.join((str(ROOT), str(AI_DIR / "src"))),
                   "HEALTHGUARD_AUTH_COOKIE": values.get("COOKIE_NAME", "healthguard_access_token"),
                   "FALLGUARD_CONFIG": ai_env.get("FALLGUARD_CONFIG") or "configs/risk_v1.yaml",
                   "FALLGUARD_TELEGRAM_ENABLED": "false", "FALLGUARD_TELEGRAM_POLLING": "false",
                   "FALLGUARD_TELEGRAM_BOT_TOKEN": "", "FALLGUARD_TELEGRAM_CHAT_ID": "",
                   "FALLGUARD_TELEGRAM_CHAT_IDS": "", "FALLGUARD_TELEGRAM_ESCALATION_CHAT_IDS": "",
                   "FALLGUARD_WEBHOOK_URL": "", "FALLGUARD_ALERT_WEBHOOK": ""})
    return ai_env


def upgrade_database(child_env):
    print("Đang kiểm tra migration PostgreSQL...", flush=True)
    try:
        result = subprocess.run([str(PYTHON), "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR,
            env=child_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Migration quá thời gian chờ. Kiểm tra kết nối PostgreSQL rồi chạy lại.") from None
    if result.returncode:
        raise RuntimeError("Không cập nhật được database. Kiểm tra PostgreSQL và DATABASE_URL trong BE/.env; dữ liệu hiện có không bị xoá.")


def wait_for_receiver(path, core, timeout=50):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require_running(core)
        if path.is_file():
            return
        time.sleep(.2)
    raise RuntimeError("Telegram polling chưa sẵn sàng. Kiểm tra mạng, bot token và cửa sổ chạy cũ.")


def launch_process(arguments: list[str], **kwargs) -> subprocess.Popen:
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(arguments, **kwargs)


def stop_process(process: subprocess.Popen) -> None:
    """Stop only this launcher's live child tree, never a port/global process name."""
    if process.poll() is None:
        if os.name == "nt":
            try:
                subprocess.run(
                    [str(TASKKILL), "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True, check=False, timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        if process.poll() is None:
            process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)
    if process.stdout is not None:
        process.stdout.close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true", help="Chạy web/API/worker; tắt Telegram cho lượt chạy này, không cần SSH/Internet.")
    parser.add_argument("--with-ai", action="store_true", help="Chạy FallGuard AI tại cổng 8010 và dùng chung bot HealthGuard.")
    parser.add_argument("--telegram-polling", action="store_true", help="Một receiver nhận /start và nút AI; không cần HTTPS tunnel.")
    options = parser.parse_args(argv)

    require_file(PYTHON, "Python virtual environment BE/.venv (cài backend trước)")
    env_values = load_env()
    require_free_port(8000)
    require_free_port(3000)
    child_env = os.environ.copy()
    child_env.update(env_values)
    child_env["PYTHONIOENCODING"] = "utf-8"
    if options.local_only:
        child_env.update({key: "" for key in TELEGRAM_ENV_KEYS})
    ai_env = None
    if options.with_ai:
        require_file(AI_PYTHON, "Python AI/.venv (cài môi trường AI trước)")
        require_free_port(8010)
        ai_env = integrated_environments(env_values, child_env)
    frontend_env = child_env.copy()
    if PORTABLE_NODE.is_dir():
        frontend_env["PATH"] = f"{PORTABLE_NODE}{os.pathsep}{frontend_env.get('PATH', '')}"
    node = shutil.which("node.exe" if os.name == "nt" else "node", path=frontend_env.get("PATH"))
    if not node:
        raise RuntimeError("Không tìm thấy Node.js. Cài Node.js rồi mở lại cửa sổ terminal.")
    require_file(NEXT_CLI, "Next.js trong FE/node_modules (chạy npm install tại FE)")

    started: list[subprocess.Popen] = []
    core: list[tuple[str, subprocess.Popen]] = []
    tunnel: subprocess.Popen | None = None
    public_url: str | None = None
    receiver_dir = None
    try:
        upgrade_database(child_env)
        print("[1/4] Đang chạy backend...", flush=True)
        backend = launch_process([str(PYTHON), "-m", "uvicorn", "app.main:app", "--port", "8000"], cwd=BACKEND_DIR, env=child_env)
        started.append(backend)
        core.append(("Backend", backend))
        wait_for_http("http://127.0.0.1:8000/health", "Backend", core)

        print("[2/4] Đang chạy worker nhắc thuốc...", flush=True)
        worker = launch_process([str(PYTHON), "-m", "app.worker"], cwd=BACKEND_DIR, env=child_env)
        started.append(worker)
        core.append(("Worker nhắc thuốc", worker))
        if options.with_ai:
            print("Đang chạy FallGuard AI (chung bot HealthGuard)...", flush=True)
            ai = launch_process([str(AI_PYTHON), "-m", "uvicorn", "healthguard_ai_gateway:create_app", "--factory", "--host", "127.0.0.1",
                "--port", "8010"], cwd=AI_DIR, env=ai_env)
            started.append(ai)
            core.append(("FallGuard AI", ai))
            wait_for_http("http://127.0.0.1:8010/health", "FallGuard AI", core, timeout_seconds=150)
        print("[3/4] Đang chạy frontend...", flush=True)
        # Launch Node directly. There is no npm.cmd wrapper that can exit early
        # and leave a Next.js process outside our known child PID tree.
        frontend = launch_process([node, str(NEXT_CLI), "dev", "--port", "3000"], cwd=FRONTEND_DIR, env=frontend_env)
        started.append(frontend)
        core.append(("Frontend", frontend))
        wait_for_http("http://127.0.0.1:3000", "Frontend", core)

        polling = options.telegram_polling or options.with_ai
        configured = bool(env_values.get("TELEGRAM_BOT_TOKEN") and (env_values.get("TELEGRAM_BOT_USERNAME") if polling else env_values.get("TELEGRAM_WEBHOOK_SECRET")))
        if options.local_only:
            print("[4/4] Chế độ local: Telegram đã tắt cho lượt chạy này.", flush=True)
        elif not configured:
            print("[4/4] Telegram chưa cấu hình đầy đủ; web/API/worker vẫn chạy.", flush=True)
        elif polling:
            print("Đang kết nối Telegram: một receiver chung cho nhắc thuốc và AI...", flush=True)
            receiver_dir = tempfile.TemporaryDirectory(prefix="healthguard-telegram-")
            ready_file = Path(receiver_dir.name) / "ready"
            receiver = launch_process([str(PYTHON), "-m", "app.telegram_polling", "--ready-file", str(ready_file)], cwd=BACKEND_DIR, env=child_env)
            started.append(receiver)
            core.append(("Telegram receiver", receiver))
            wait_for_receiver(ready_file, core)
        else:
            print("[4/4] Đang tạo HTTPS tunnel và đăng ký Telegram webhook...", flush=True)
            try:
                require_file(SSH, "OpenSSH")
                tunnel = launch_process([
                    str(SSH), "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30",
                    "-o", "ConnectTimeout=10", "-o", "ExitOnForwardFailure=yes",
                    "-R", "80:127.0.0.1:8000", "nokey@localhost.run",
                ], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
                started.append(tunnel)
                public_url = wait_for_tunnel(tunnel)
                set_telegram_webhook(env_values, public_url)
                if tunnel.poll() is not None:
                    raise RuntimeError("HTTPS tunnel đã dừng")
            except (RuntimeError, OSError):
                print("Telegram webhook chưa kết nối được. Web/API/worker vẫn chạy; kiểm tra mạng/SSH và khởi động lại nếu cần liên kết Telegram.", flush=True)
                if tunnel is not None:
                    stop_process(tunnel)
                    started.remove(tunnel)
                tunnel, public_url = None, None

        require_running(core)
        print("\nHealthGuard đã sẵn sàng:")
        print("  Website: http://localhost:3000")
        print("  API docs: http://localhost:8000/docs")
        if options.with_ai:
            print("  AI: chủ nhóm chọn hồ sơ tại Website > Giám sát té ngã")
        print("  Telegram: polling chung đã sẵn sàng" if polling and configured and not options.local_only else (f"  Telegram webhook: {public_url}" if public_url else "  Telegram webhook: chưa bật"))
        print("Giữ cửa sổ này mở. Nhấn Ctrl+C để tắt các tiến trình đã mở.", flush=True)
        while True:
            require_running(core)
            if tunnel is not None and tunnel.poll() is not None:
                print("HTTPS tunnel Telegram đã dừng; web/API/worker vẫn đang chạy. Khởi động lại để kết nối lại webhook.", flush=True)
                tunnel = None
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nĐang tắt HealthGuard...", flush=True)
        return 0
    except OSError:
        raise RuntimeError("Không khởi động được một tiến trình HealthGuard. Kiểm tra Python/Node và quyền chạy chương trình.") from None
    finally:
        for process in reversed(started):
            try:
                stop_process(process)
            except (OSError, subprocess.TimeoutExpired):
                print(f"Chưa dừng được tiến trình đã mở PID {process.pid}; các tiến trình còn lại vẫn được dọn dẹp.", file=sys.stderr)
        if receiver_dir is not None:
            receiver_dir.cleanup()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        raise SystemExit(1)
