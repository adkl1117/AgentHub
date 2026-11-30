"""各平台 5 小时 / 每周限额。只用本机能合法拿到的信息，不碰各家的登录令牌。

- Claude Code：官方状态栏（statusLine）会把 rate_limits.five_hour / seven_day 传给状态栏脚本，
  scripts/claude_statusline.py 收到后推送到 AgentHub（POST /api/limits/claude）。仅 Pro/Max 订阅有。
- Codex：优先向本机 codex app-server 查询官方限额，失败时读取 rollout 会话记录。
- Antigravity：没有官方的只读额度接口，只能在 agy 里输入 /usage 查看，这里不读取。
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def _window(used: Any, resets_at: Any, minutes: Any = None) -> dict[str, Any] | None:
    if not isinstance(used, (int, float)):
        return None
    return {"used": round(float(used), 1),
            "resets_at": float(resets_at) if isinstance(resets_at, (int, float)) else None,
            "minutes": minutes}


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def read_codex_limits(home: Path | None = None, max_files: int = 5) -> dict[str, Any] | None:
    root = (home or codex_home()) / "sessions"
    if not root.is_dir():
        return None
    files = sorted(root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    # 旧会话被续上时 mtime 也会变新，所以不能只看最新的文件：比较每个文件最后一条限额记录的时间戳
    best: tuple[float, dict[str, Any]] | None = None
    for f in files[:max_files]:
        found = _last_codex_limits(f)
        if found and (best is None or found[0] > best[0]):
            best = found
    return best[1] if best else None


def _ts(value: Any, fallback: float) -> float:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return fallback


def _last_codex_limits(f: Path) -> tuple[float, dict[str, Any]] | None:
    try:
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        mtime = f.stat().st_mtime
    except OSError:
        return None
    for line in reversed(lines):
        if '"rate_limits"' not in line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = ev.get("payload", ev) if isinstance(ev, dict) else {}
        rl = payload.get("rate_limits") if isinstance(payload, dict) else None
        if not isinstance(rl, dict):
            continue
        at = _ts(ev.get("timestamp"), mtime)
        out: dict[str, Any] = {"source": "本机会话记录", "at": at}
        for key in ("primary", "secondary"):
            w = rl.get(key) or {}
            mins = w.get("window_minutes") or w.get("window_duration_mins")
            resets = w.get("resets_at")
            if resets is None and isinstance(w.get("resets_in_seconds"), (int, float)):
                resets = at + w["resets_in_seconds"]
            win = _window(w.get("used_percent"), resets, mins)
            if not win:
                continue
            slot = "five_hour" if mins == 300 else "seven_day" if mins == 10080 else (
                "five_hour" if key == "primary" else "seven_day")
            out[slot] = win
        if "five_hour" in out or "seven_day" in out:
            return at, out
    return None


def parse_codex_rate_limits(result: dict, at: float) -> dict | None:
    if not isinstance(result, dict):
        return None
    by_id = result.get("rateLimitsByLimitId")
    rl = by_id.get("codex") if isinstance(by_id, dict) else None
    if not isinstance(rl, dict):
        rl = result.get("rateLimits")
    if not isinstance(rl, dict):
        return None
    out = {"source": "Codex 官方接口", "at": at, "live": True}
    for key, default in (("primary", "five_hour"), ("secondary", "seven_day")):
        w = rl.get(key)
        if isinstance(w, dict):
            mins = w.get("windowDurationMins")
            win = _window(w.get("usedPercent"), w.get("resetsAt"), mins)
            if win:
                out["five_hour" if mins == 300 else "seven_day" if mins == 10080 else default] = win
    if rl.get("planType"):
        out["plan"] = rl["planType"]
    return out if "five_hour" in out or "seven_day" in out else None


def read_codex_limits_live(cmd: list[str] | None = None, timeout: float = 15) -> dict | None:
    deadline = time.monotonic() + timeout
    try:
        if cmd is None:
            override = os.environ.get("AGENTHUB_CODEX_CMD")
            if override:
                cmd = shlex.split(override, posix=os.name != "nt")
                if os.name == "nt":
                    cmd = [arg.strip('"') for arg in cmd]
            elif exe := shutil.which("codex"):
                cmd = [exe]
        if not cmd:
            return None
        proc = subprocess.Popen([*cmd, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (ValueError, OSError):
        return None

    result = None

    def exchange():
        nonlocal result
        try:
            with proc.stdout:
                for msg in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "agenthub", "version": "0"}}},
                            {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    try:
                        reply = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(reply, dict) and reply.get("id") == 2:
                        if "error" not in reply:
                            result = parse_codex_rate_limits(reply.get("result"), time.time())
                        break
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=exchange, daemon=True)
    reader.start()
    reader.join(max(0, deadline - time.monotonic()))
    timed_out = reader.is_alive()
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=max(0, min(5, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        if os.name == "nt":  # .cmd 启动的子进程也可能持有管道
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        proc.kill()
        proc.wait()
    return None if timed_out else result


class Limits:
    CODEX_TTL = 60

    def __init__(self, state_file: Path | None = None, codex_live=read_codex_limits_live,
                 codex_files=read_codex_limits) -> None:
        self._data: dict[str, Any] = {
            "claude": {"hint": "还没收到数据：打开 Claude Code 命令行窗口（桌面版不会推送）后每分钟更新；没装状态栏请先运行 scripts\\install_claude_statusline.py"},
            "codex": {"hint": "等待 Codex 限额数据"},
            "antigravity": {"hint": "没有官方查询接口，请在 agy 里输入 /usage 查看"},
        }
        self._live, self._files = codex_live, codex_files
        self._lock = threading.Lock()
        self._state_file = state_file
        if state_file:
            try:
                entry = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(entry, dict) and isinstance(entry.get("at"), (float, int)):
                    valid = False
                    for key in ("five_hour", "seven_day"):
                        w = entry.pop(key, None)
                        if isinstance(w, dict) and (win := _window(w.get("used"), w.get("resets_at"), w.get("minutes"))):
                            entry[key] = win
                            valid = True
                    if valid:
                        self._data["claude"] = entry
            except (OSError, ValueError):
                pass

    def start(self) -> None:
        def run():
            while True:
                self.refresh_codex()
                time.sleep(self.CODEX_TTL)
        threading.Thread(target=run, daemon=True).start()

    def refresh_codex(self) -> None:
        try:
            entry = self._live()
        except Exception:
            entry = None
        if entry is None:
            try:
                fallback = self._files()
            except Exception:
                return
            if not fallback:
                return
            entry = {**fallback, "live": False, "hint": "使用 Codex 后更新"}
        with self._lock:
            if entry.get("live") or entry["at"] > self._data["codex"].get("at", 0):
                self._data["codex"] = entry

    def update_claude(self, rate_limits: dict[str, Any]) -> None:
        out = {}
        for key, mins in (("five_hour", 300), ("seven_day", 10080)):
            w = rate_limits.get(key)
            if isinstance(w, dict) and (win := _window(w.get("used_percentage"), w.get("resets_at"), mins)):
                out[key] = win
        if out:
            with self._lock:
                out.update(source="Claude Code 状态栏", at=time.time(), live=False,
                           hint="打开 Claude Code 命令行窗口后每分钟更新（桌面版不会推送）")
                self._data["claude"] = out
                if self._state_file:
                    try:  # 写盘失败不影响内存里的数据
                        self._state_file.parent.mkdir(parents=True, exist_ok=True)
                        tmp = self._state_file.with_suffix(".tmp")
                        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
                        os.replace(tmp, self._state_file)
                    except OSError:
                        pass

    def get(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            data = json.loads(json.dumps(self._data))
        for v in data.values():
            if "at" not in v:
                continue
            v["age"] = int(now - v["at"])
            for k in ("five_hour", "seven_day"):
                w = v.get(k)
                if w and w.get("resets_at") and v["at"] < w["resets_at"] < now:
                    v[k] = {"used": 0.0, "resets_at": None, "minutes": w.get("minutes"), "stale": True}
        return data
