"""路径与配置。默认全部放在 D:\\AgentHub（可用环境变量 AGENTHUB_HOME 改）。"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def default_home() -> Path:
    env = os.environ.get("AGENTHUB_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32":
        return Path(r"D:\AgentHub")
    return REPO_ROOT


@dataclass
class Settings:
    home: Path = field(default_factory=default_home)
    host: str = "127.0.0.1"
    port: int = int(os.environ.get("AGENTHUB_PORT", "8765"))
    token: str = os.environ.get("AGENTHUB_TOKEN", "")
    max_depth: int = 2            # 主 agent 深度 0；子 agent 最多再往下调到深度 2
    max_concurrent: int = 5       # 全局 CLI 并发上限，项目还受调度策略限制
    default_timeout_min: int = 10
    max_message_chars: int = 2000  # 单条传话上限，逼大家写精简
    max_summary_chars: int = 500
    max_event_chars: int = 8000    # 事件正文上限
    max_event_chain: int = 2       # agent 上报的事件最多再引出几层新工单（防循环）
    schedule_tick_sec: float = 30
    parent_wait_hours: float = 24  # 子 agent 等上级答复的上限，超过就把调用标为失败
    stale_agent_hours: float = float(os.environ.get("AGENTHUB_STALE_HOURS", "6"))  # 在岗 agent 超过这么久没动静且没有进行中的调用，标为 expired

    @property
    def data_dir(self) -> Path:
        return self.home / "data"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "hub.db"

    @property
    def log_dir(self) -> Path:
        return self.home / "logs"

    @property
    def work_dir(self) -> Path:
        """改代码的工单在这里建 git worktree，一张单子一个目录。"""
        return self.home / "work"

    @property
    def scope_file(self) -> Path:
        return self.home / "config" / "scope.json"

    @property
    def rules_file(self) -> Path:
        local = self.home / "config" / "rules.json"
        return local if local.exists() else REPO_ROOT / "config" / "rules.json"

    @property
    def agents_file(self) -> Path:
        local = self.home / "config" / "agents.json"
        return local if local.exists() else REPO_ROOT / "config" / "agents.json"


def load_agents(path: Path) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return {k: v for k, v in data.items() if not k.startswith("_")}
