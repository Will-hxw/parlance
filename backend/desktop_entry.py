"""Standalone Windows desktop entrypoint for PyInstaller portable build (Parlance.exe)."""

from __future__ import annotations

import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import multiprocessing
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))
BASE_URL = f"http://{HOST}:{PORT}"
HEALTH_URL = f"{BASE_URL}/api/health"
_MUTEX_HANDLE = None


def _acquire_single_instance_mutex() -> bool:
    """Acquire an OS-level named mutex on Windows using thread-safe get_last_error()."""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Local\\ParlanceMeetingAI_SingleInstance")
        err_code = ctypes.get_last_error()
        if not handle:
            return True
        if err_code == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def _show_error_dialog(title: str, message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
        except Exception:
            pass


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def _is_server_alive(timeout: float = 0.8) -> bool:
    """Verify local 127.0.0.1 health endpoint belongs specifically to Parlance."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH_URL, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and data.get("service") == "meeting-ai-backend"
    except Exception:
        return False


def _find_chromium_browser() -> str | None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return None


def _open_desktop_window() -> None:
    browser = _find_chromium_browser()
    if browser:
        try:
            subprocess.Popen(
                [browser, f"--app={BASE_URL}", "--window-size=1440,860"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return
        except Exception:
            pass
    webbrowser.open(BASE_URL)


def _wait_and_open_window() -> None:
    for _ in range(100):
        if _is_server_alive(timeout=0.6):
            _open_desktop_window()
            return
        time.sleep(0.25)


def _setup_headless_streams() -> None:
    """Prevent crashes in PyInstaller --noconsole mode where sys.stdout/stderr may be None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> None:
    multiprocessing.freeze_support()

    # If already running (or another instance is currently booting), just focus/open the window
    if _is_server_alive(timeout=0.8):
        _open_desktop_window()
        return

    if not _acquire_single_instance_mutex():
        _wait_and_open_window()
        return

    from app.config import DATA_DIR, ensure_data_dirs
    from app.logging_bus import RedactSecretsFilter

    ensure_data_dirs()
    _setup_headless_streams()

    file_handler = RotatingFileHandler(
        DATA_DIR / "parlance.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.addFilter(RedactSecretsFilter())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[file_handler],
        force=True,
    )

    if _is_port_in_use(HOST, PORT):
        _show_error_dialog(
            "Parlance 启动失败",
            f"本地端口 {HOST}:{PORT} 已被其他程序占用。\n请关闭占用该端口的程序，或在环境变量中设置 PORT=8766 后重新启动。",
        )
        return

    opener = threading.Thread(target=_wait_and_open_window, daemon=True)
    opener.start()

    import uvicorn
    from app.main import app

    try:
        uvicorn.run(
            app,
            host=HOST,
            port=PORT,
            log_config=None,
            access_log=False,
        )
    except Exception as exc:
        logging.exception("Parlance server exited unexpectedly")
        _show_error_dialog("Parlance 启动异常", f"本地服务启动失败：{exc}")


if __name__ == "__main__":
    main()
