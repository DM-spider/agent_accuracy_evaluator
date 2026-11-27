# -*- coding: utf-8 -*-
"""启动本地测评页面。"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _existing_instance(url):
    try:
        with urllib.request.urlopen(f"{url}api/platform/status", timeout=1) as response:
            payload = json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if (isinstance(payload, dict)
            and isinstance(payload.get("password_login_available"), bool)
            and isinstance(payload.get("pending_sessions"), list)):
        return payload
    return None


def _port_accepts_connections(host, port):
    target = "127.0.0.1" if host in {"", "0.0.0.0"} else host
    try:
        with socket.create_connection((target, port), timeout=0.5):
            return True
    except OSError:
        return False


def _open_url(url):
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> None:
    if not getattr(sys, "frozen", False) and find_spec("uvicorn") is None:
        venv = ROOT / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if python.is_file() and Path(sys.prefix).resolve() != venv.resolve():
            os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
        raise SystemExit("当前 Python 环境缺少 uvicorn，请在项目虚拟环境中运行 python -m pip install -r requirements.txt。")

    import uvicorn

    from evaluator.app import app
    from evaluator.settings import load_settings

    settings = load_settings()
    app_cfg = settings.get("app") or {}
    host = app_cfg.get("host") or "127.0.0.1"
    port = int(app_cfg.get("port") or 8765)
    url = f"http://{host}:{port}/"

    if _existing_instance(url) is not None:
        print(f"测评服务已在运行，直接打开: {url}")
        if app_cfg.get("open_browser", True):
            _open_url(url)
        return
    if _port_accepts_connections(host, port):
        raise SystemExit(f"端口 {host}:{port} 已被其他程序占用，请关闭占用程序或修改 settings.toml 中的 app.port。")

    def _open():
        time.sleep(1.2)
        _open_url(url)

    if app_cfg.get("open_browser", True):
        threading.Thread(target=_open, daemon=True).start()

    print(f"智能体数值准确性测评: {url}")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
