"""把 AgentHub 状态栏写进 Claude Code 的用户设置，让控制台能显示 Claude Code 的 5 小时 / 每周限额。

用法（在 AgentHub 代码目录里）：
    .venv\\Scripts\\python scripts\\install_claude_statusline.py
会先把原来的 settings.json 备份成 settings.json.bak。已有别的状态栏时默认不覆盖，加 --force 才替换。
refreshInterval=60：Claude Code 开着时每 60 秒重跑一次状态栏，所以限额每分钟推送一次。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def command() -> str:
    return f'"{Path(sys.executable)}" "{HERE / "claude_statusline.py"}"'


def install(settings: Path, force: bool = False, interval: int = 60) -> str:
    cfg = json.loads(settings.read_text(encoding="utf-8")) if settings.exists() else {}
    old = cfg.get("statusLine") or {}
    if old and "claude_statusline.py" not in str(old.get("command", "")) and not force:
        return f"已有别的状态栏，没有改动：{old.get('command')}（加 --force 替换）"
    if settings.exists():
        shutil.copy2(settings, settings.with_suffix(".json.bak"))
    cfg["statusLine"] = {"type": "command", "command": command(), "padding": 0, "refreshInterval": interval}
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"已写入 {settings}"


def main() -> None:
    ap = argparse.ArgumentParser(description="配置 Claude Code 状态栏，推送限额给 AgentHub")
    ap.add_argument("--settings", default=str(Path.home() / ".claude" / "settings.json"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--interval", type=int, default=60)
    a = ap.parse_args()
    print(install(Path(a.settings), a.force, a.interval))


if __name__ == "__main__":
    main()
