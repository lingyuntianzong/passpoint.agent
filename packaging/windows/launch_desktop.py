"""Portable desktop launcher for PassPoint.agent (auto-port + wait-for-ready browser open)."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn


def _pick_port(preferred: int = 8765) -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return preferred


def _open_when_ready(url: str) -> None:
    ping_url = f"{url}/ping"
    for _ in range(80):
        try:
            with urllib.request.urlopen(ping_url, timeout=1.5) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            pass
        time.sleep(0.25)
    webbrowser.open(url)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("PASSPOINT_DATA_DIR", str(data_dir))
    os.environ.setdefault("PASSPOINT_HOST", "127.0.0.1")

    port = int(os.environ.get("PASSPOINT_PORT") or _pick_port(8765))
    url = f"http://127.0.0.1:{port}"
    no_browser = "--no-browser" in sys.argv

    print("============================================================")
    print("  及格点.agent · PassPoint.agent Beta (Windows x64)")
    print(f"  访问地址: {url}")
    print(f"  数据目录: {data_dir}")
    print("  提示: 使用期间请保持本窗口开启；关闭窗口或按 Ctrl+C 停止服务。")
    print("============================================================", flush=True)

    if not no_browser:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()

    from passpoint.server import create_app

    app = create_app(data_dir / "passpoint_autonomous.sqlite3")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
