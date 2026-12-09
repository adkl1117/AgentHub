import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from agenthub import instance
from agenthub.server import build_app

ROOT = str(Path(__file__).resolve().parent.parent)


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_second_lock_fails_in_subprocess(tmp_path):
    lock = instance.acquire_lock(tmp_path, 8765)
    code = ("import sys, json; sys.path.insert(0, sys.argv[1])\n"
            "from agenthub import instance\n"
            "try:\n    instance.acquire_lock(sys.argv[2]); print('GOT')\n"
            "except instance.AlreadyRunning as e:\n    print(json.dumps(e.info))\n")
    out = subprocess.run([sys.executable, "-c", code, ROOT, str(tmp_path)],
                         capture_output=True, text=True, timeout=30).stdout.strip()
    assert out != "GOT"
    info = json.loads(out)
    assert info["pid"] == instance.read_info(tmp_path)["pid"] and info["port"] == 8765
    lock.close()


def test_port_in_use():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
    port = s.getsockname()[1]
    assert instance.port_in_use("127.0.0.1", port)
    s.close()
    assert not instance.port_in_use("127.0.0.1", port)


def test_bind_socket_twice_fails():
    a = instance.bind_socket("127.0.0.1", 0)
    port = a.getsockname()[1]
    try:
        with pytest.raises(OSError, match="无法监听"):
            instance.bind_socket("127.0.0.1", port)
    finally:
        a.close()


def test_health_and_hub_agents(hub):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port,
                                           log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        h = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health").read())
        assert h["ok"] and h["pid"] and h["code_dir"] and h["db"] and h["version"]
    finally:
        server.should_exit = True
        th.join(5)
    r = hub.list_agents()
    assert r["hub"]["pid"] == h["pid"] and r["hub"]["db"] == h["db"] and r["hub"]["code_dir"]
