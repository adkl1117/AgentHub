"""单实例保护：数据目录里的进程锁 + 端口探测 + 独占绑定。

Windows 上 uvicorn 默认给监听 socket 设 SO_REUSEADDR，会让第二个进程也绑上同一端口，
请求随机落到不同实例；所以这里自己建 socket，Windows 上改用 SO_EXCLUSIVEADDRUSE。
"""
from __future__ import annotations

import atexit
import json
import os
import socket
import sys
import time
from pathlib import Path

from .config import REPO_ROOT

LOCK_NAME = "agenthub.lock"
PID_NAME = "agenthub.pid.json"


class AlreadyRunning(Exception):
    """已经有一个实例持有锁；info 是它写下的 pid.json 内容（可能为空）。"""

    def __init__(self, info: dict):
        super().__init__("AgentHub 已经在运行")
        self.info = info


def read_info(data_dir: Path | str) -> dict:
    try:
        return json.loads((Path(data_dir) / PID_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _try_lock(f) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def acquire_lock(data_dir: Path | str, port: int = 0):
    """拿数据目录的独占锁，返回要一直持有的文件句柄；拿不到抛 AlreadyRunning。"""
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    f = open(d / LOCK_NAME, "a+b")
    if not _try_lock(f):
        f.close()
        raise AlreadyRunning(read_info(d))
    pid_file = d / PID_NAME
    pid_file.write_text(json.dumps({
        "pid": os.getpid(), "python": sys.executable, "code_dir": str(REPO_ROOT),
        "port": port, "started_at": time.time()}, ensure_ascii=False), encoding="utf-8")

    def cleanup() -> None:
        try:
            if read_info(d).get("pid") == os.getpid():
                pid_file.unlink()
        except OSError:
            pass
    atexit.register(cleanup)
    return f


def port_in_use(host: str, port: int) -> bool:
    """connect 探测：有人在听就是 True。"""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def bind_socket(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl is not None:
                sock.setsockopt(socket.SOL_SOCKET, excl, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
    except OSError as e:
        sock.close()
        raise OSError(f"无法监听 {host}:{port}（{e}）：端口可能被别的程序占用，"
                      f"可用 netstat -ano | findstr :{port} 查是哪个进程") from e
    sock.set_inheritable(True)
    return sock
