from __future__ import annotations

import time
import urllib.error
import urllib.request
import webbrowser
import socket
import os
from pathlib import Path
from threading import Thread

import uvicorn


HOST = "127.0.0.1"
PREFERRED_PORT = 8000


def _available_port() -> int:
    for port in range(PREFERRED_PORT, PREFERRED_PORT + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((HOST, port))
                return port
            except OSError:
                continue
    raise RuntimeError("Ports 8000–8019 are all in use. Close an older Fieldwatch server and try again.")


def _open_browser_when_ready(url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status < 400:
                    webbrowser.open_new_tab(url)
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.5)


if __name__ == "__main__":
    # Resolve app.py and the web assets relative to this launcher, even when
    # VS Code starts the script with a different working directory.
    project_root = Path(__file__).resolve().parent
    os.chdir(project_root)
    port = _available_port()
    url = f"http://{HOST}:{port}/"
    print(f"Starting Fieldwatch from {project_root} at {url}")
    Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()
    uvicorn.run("app:app", host=HOST, port=port, reload=False)
