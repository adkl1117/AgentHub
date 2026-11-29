"""各平台 5 小时 / 每周限额。只用本机能合法拿到的信息，不碰各家的登录令牌。

- Claude Code：官方状态栏（statusLine）会把 rate_limits.five_hour / seven_day 传给状态栏脚本，
  scripts/claude_statusline.py 收到后推送到 AgentHub（POST /api/limits/claude）。仅 Pro/Max 订阅有。
- Codex：读本机会话记录 ~/.codex/sessions/**/rollout-*.jsonl 里最近一条 token_count 事件的
  rate_limits.primary / secondary（已用 Codex 0.171 的会话记录核对）。
- Antigravity：没有官方的只读额度接口，只能在 agy 里输入 /usage 查看，这里不读取。
"""
from __future__ import annotations

import json
import os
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


class Limits:
    CODEX_TTL = 60  # Codex 限额每分钟从本机会话记录重读一次

    def __init__(self) -> None:
        self._data: dict[str, Any] = {
            "claude": {"hint": "运行 scripts\\install_claude_statusline.py 配置状态栏，打开 Claude Code 后显示"},
            "codex": {"hint": "用过一次 Codex 后显示"},
            "antigravity": {"hint": "没有官方查询接口，请在 agy 里输入 /usage 查看"},
        }
        self._codex_at = 0.0
        self._lock = threading.Lock()

    def update_claude(self, rate_limits: dict[str, Any]) -> None:
        out: dict[str, Any] = {"source": "Claude Code 状态栏", "at": time.time()}
        for key, mins in (("five_hour", 300), ("seven_day", 10080)):
            w = rate_limits.get(key) or {}
            win = _window(w.get("used_percentage"), w.get("resets_at"), mins)
            if win:
                out[key] = win
        if len(out) > 2:
            with self._lock:
                self._data["claude"] = out

    def get(self) -> dict[str, Any]:
        if time.time() - self._codex_at > self.CODEX_TTL:
            self._codex_at = time.time()
            try:
                c = read_codex_limits()
            except Exception:
                c = None
            if c:
                with self._lock:
                    self._data["codex"] = c
        now = time.time()
        with self._lock:
            data = json.loads(json.dumps(self._data))
        for v in data.values():  # 已过重置时间的窗口不再显示旧数字
            for k in ("five_hour", "seven_day"):
                w = v.get(k)
                if w and w.get("resets_at") and w["resets_at"] < now:
                    v[k] = {"used": 0.0, "resets_at": None, "minutes": w.get("minutes"), "stale": True}
        return data
