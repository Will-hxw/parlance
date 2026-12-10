"""Standalone Windows desktop entrypoint for PyInstaller portable build (Parlance.exe)."""

from __future__ import annotations

import logging
import multiprocessing
import os
import shutil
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


def _is_server_alive(timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=timeout) as resp:
            return resp.status == 200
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


def _setup_headless_streams(data_dir: Path) -> None:
    """Prevent crashes in PyInstaller --noconsole mode where sys.stdout/stderr may be None."""
    data_dir.mkdir(parents=True, exist_ok=True)
    log_file = data_dir / "parlance.log"
    if sys.stdout is None:
        sys.stdout = open(log_file, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(log_file, "a", encoding="utf-8", buffering=1)


def main() -> None:
    multiprocessing.freeze_support()

    # If already running, just pop open the desktop window immediately
    if _is_server_alive(timeout=0.8):
        _open_desktop_window()
        return

    from app.config import DATA_DIR, ensure_data_dirs

    ensure_data_dirs()
    _setup_headless_streams(DATA_DIR)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(DATA_DIR / "parlance.log", encoding="utf-8")],
        force=True,
    )

    opener = threading.Thread(target=_wait_and_open_window, daemon=True)
    opener.start()

    import uvicorn
    from app.main import app

    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
